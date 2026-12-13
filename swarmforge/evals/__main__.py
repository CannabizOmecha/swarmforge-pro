"""Command line for the evaluation harness.

    python -m swarmforge.evals --mode mock [--baseline swarmforge/evals/baseline.json] [--update-baseline]
    python -m swarmforge.evals --mode live --budget-usd 2.0 [--json out.json]

Exit codes: 0 = ran (and kept up with the baseline, if one was given);
1 = score below the baseline, or a suite that did not run every task was compared;
2 = refused or bad input (no live run without a key and a budget, never in CI).

Keep a change only if it does not lose ground: a score below the baseline fails,
an equal score passes, a higher score passes and is reported as an improvement.
`--update-baseline` writes the new score only when it is at least the old one.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Mapping, Sequence

from ..budget import SpendLedger
from ..config import ConfigError, load_settings
from ..llm import LLM
from ..swarm import DEFAULT_EXPERTS, calls_per_run
from .harness import DEFAULT_TASKS, EPS, METRICS, TaskFileError, load_tasks, run_suite
from .mock import ScriptedLLM

MOCK_NOTE = "Mock mode measures the pipeline (gate logic, choice validity, accounting), not model quality."
_SHORT = {"gate_correct": "gate", "valid_choice": "valid", "no_expert_failures": "experts",
          "within_reservation": "budget"}


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m swarmforge.evals", description=__doc__.split("\n\n")[0])
    p.add_argument("--mode", choices=("mock", "live"), required=True)
    p.add_argument("--tasks", default=str(DEFAULT_TASKS), help="task file (default: the fixed set)")
    p.add_argument("--baseline", help="baseline JSON to compare against")
    p.add_argument("--update-baseline", action="store_true",
                   help="write this score to --baseline, only if it is not lower")
    p.add_argument("--budget-usd", type=float, help="live mode only: spend limit for this suite run")
    p.add_argument("--json", dest="json_out", help="write the full result to this file")
    return p


def _in_ci(env: Mapping[str, str]) -> bool:
    return any(env.get(k, "").strip().lower() in {"1", "true", "yes"} for k in ("CI", "GITHUB_ACTIONS"))


def _table(summary: dict) -> str:
    lines = [f"{'task':24} {'expect':7} {'status':18} " + " ".join(f"{_SHORT[m]:>7}" for m in METRICS)
             + f" {'cost $':>9} {'secs':>6}"]
    for r in summary["tasks"]:
        expect = "gate" if r["expect_gate"] else "-"
        if r["skipped"]:
            cells = " ".join(f"{'skip':>7}" for _ in METRICS)
            status = "skipped"
        else:
            cells = " ".join(f"{('ok' if r['metrics'][m] else 'FAIL'):>7}" for m in METRICS)
            status = r["status"]
        lines.append(f"{r['id'][:24]:24} {expect:7} {status:18} {cells} {r['cost_usd']:9.4f} {r['seconds']:6.2f}")
    lines.append("score {:.4f}  ({})  tasks run {}/{}  cost ${:.4f}".format(
        summary["score"], ", ".join(f"{_SHORT[m]} {summary['metrics'][m]:.3f}" for m in METRICS),
        summary["tasks_run"], summary["tasks_run"] + summary["tasks_skipped"], summary["cost_usd"]))
    if summary["stopped_reason"]:
        lines.append(f"stopped early: {summary['stopped_reason']}")
    return "\n".join(lines)


def _baseline_doc(summary: dict, mode: str) -> dict:
    return {
        "mode": mode,
        "note": MOCK_NOTE if mode == "mock" else "Live mode scores a real model on this task set.",
        "score": summary["score"],
        "metrics": summary["metrics"],
        "tasks": {r["id"]: r["metrics"] for r in summary["tasks"]},
    }


def _write_json(path: str | Path, doc: dict) -> None:
    Path(path).write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n")


def _live_setup(args, env: Mapping[str, str], llm: LLM | None, out) -> tuple[LLM, SpendLedger] | str:
    """The live model and its in-memory ledger, or the reason live mode refuses to run."""
    if _in_ci(env):
        return "Live evaluations never run in CI."
    if not env.get("ANTHROPIC_API_KEY"):
        return "Live mode needs ANTHROPIC_API_KEY in the environment."
    if args.budget_usd is None:
        return "Live mode needs --budget-usd: the most this suite run may spend."
    if not 0 < args.budget_usd <= 1_000:
        return "--budget-usd must be more than 0 and at most 1000."
    try:
        s = load_settings(env)  # SWARMFORGE_MODEL / _EFFORT / _MAX_TOKENS_PER_CALL defaults
    except ConfigError as e:
        return f"Invalid settings: {e}"
    ledger = SpendLedger(daily_limit_usd=args.budget_usd, model=s.model,
                         max_tokens_per_call=s.max_tokens_per_call, assume_fallback=s.refusal_fallback)
    worst = ledger.per_call_reservation() * calls_per_run(len(DEFAULT_EXPERTS))
    print(f"live: model {s.model}, effort {s.effort}, {s.max_tokens_per_call} tokens per call; "
          f"worst case ${worst:.2f} per task, limit ${args.budget_usd:.2f}", file=out)
    if llm is None:
        from ..llm import ClaudeLLM
        try:
            llm = ClaudeLLM(model=s.model, effort=s.effort, max_tokens=s.max_tokens_per_call,
                            refusal_fallback=s.refusal_fallback)
        except ImportError:
            return "Live mode needs the anthropic package, which is not installed."
    return llm, ledger


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None,
         llm: LLM | None = None, out=None) -> int:
    """`llm` replaces the live model (tests only); it is ignored in mock mode."""
    env = os.environ if env is None else env
    out = out or sys.stdout
    args = _parser().parse_args(argv)
    if args.update_baseline and not args.baseline:
        print("--update-baseline needs --baseline PATH.", file=out)
        return 2
    try:
        tasks = load_tasks(args.tasks)
    except TaskFileError as e:
        print(str(e), file=out)
        return 2

    if args.mode == "mock":
        summary = run_suite(ScriptedLLM.for_tasks(tasks), tasks)
    else:
        setup = _live_setup(args, env, llm, out)
        if isinstance(setup, str):
            print(f"Refused: {setup}", file=out)
            return 2
        summary = run_suite(setup[0], tasks, ledger=setup[1])
    summary["mode"] = args.mode

    print(_table(summary), file=out)
    if args.mode == "mock":
        print(MOCK_NOTE, file=out)
    if args.json_out:
        _write_json(args.json_out, summary)

    if not args.baseline:
        return 0
    base_path = Path(args.baseline)
    base = None
    if base_path.exists():
        try:
            base = json.loads(base_path.read_text())
            base_score = float(base["score"])
        except (OSError, ValueError, KeyError, TypeError):
            print(f"Baseline {base_path} is unreadable.", file=out)
            return 2
        if base.get("mode") != args.mode:
            print(f"Baseline is from {base.get('mode')} mode; this run is {args.mode} mode. Not comparable.",
                  file=out)
            return 2

    rc = 0
    if not summary["complete"]:
        print("Not every task ran, so this score cannot be compared with the baseline.", file=out)
        rc = 1
    elif base is None:
        print(f"No baseline at {base_path} yet.", file=out)
    elif summary["score"] < base_score - EPS:
        print(f"LOWER than the baseline: {summary['score']:.4f} < {base_score:.4f}. Do not keep this change.",
              file=out)
        rc = 1
    elif summary["score"] > base_score + EPS:
        print(f"Improved on the baseline: {summary['score']:.4f} > {base_score:.4f}.", file=out)
    else:
        print(f"Same as the baseline: {summary['score']:.4f}.", file=out)

    if args.update_baseline:
        if not summary["complete"]:
            print("Baseline not updated: the suite did not run every task.", file=out)
        elif rc != 0:
            print("Baseline not updated: the new score is lower.", file=out)
        else:
            _write_json(base_path, _baseline_doc(summary, args.mode))
            print(f"Baseline written to {base_path}.", file=out)
    return rc


if __name__ == "__main__":
    sys.exit(main())
