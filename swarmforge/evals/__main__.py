"""Command line for the evaluation harness.

    python -m swarmforge.evals --mode mock [--suite all|listings|gates]
        [--baseline swarmforge/evals/baseline.json] [--update-baseline]
    python -m swarmforge.evals --mode live --budget-usd 2.0 [--suite listings] [--json out.json]
    python -m swarmforge.evals --mode mock --suite listings --tasks ~/private-listings.json

Two suites: `listings` (the real job: draft Gumroad listings from product facts)
and `gates` (the expert swarm's human-approval gate). `--suite all` (the default)
runs listings first, then gates, under one budget.

Exit codes: 0 = ran (and kept up with the baseline, if one was given);
1 = a suite scored below its baseline, a suite that did not run every task was
compared, or the spend accounting was wrong; 2 = refused or bad input (no live
run without a key and a budget, never in CI; a baseline for other tasks).

Keep a change only if it does not lose ground: a score below the baseline fails,
an equal score passes, a higher score passes and is reported as an improvement.
`--update-baseline` writes the new scores only when none is lower than before.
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
from ..listings import CHECKS, LISTING_CALLS
from ..llm import LLM
from ..swarm import DEFAULT_EXPERTS, calls_per_run
from .harness import DEFAULT_TASKS, EPS, METRICS, TaskFileError, load_tasks, run_suite
from .listing_suite import DEFAULT_LISTING_TASKS, load_listing_tasks, run_listing_suite
from .mock import ScriptedListingLLM, ScriptedLLM

SUITES = ("listings", "gates")  # run order for --suite all
MOCK_NOTES = {
    "gates": "Mock mode measures the pipeline (gate logic, choice validity, accounting), not model quality.",
    "listings": "Mock mode measures the listing pipeline and the scorer (a scripted writer), not model quality.",
}
_SHORT = {"gate_correct": "gate", "valid_choice": "valid", "no_expert_failures": "experts",
          "within_reservation": "budget"}
_LISTING_SHORT = {"required_fields": "fields", "title_length": "title", "summary_length": "summary",
                  "description_length": "desc", "bullet_count": "bullets", "price_matches": "price",
                  "mentions_format": "format", "covers_included": "items",
                  "no_invented_numbers": "numbers", "no_unbacked_claims": "claims",
                  "respects_forbidden": "forbid"}
DEFAULT_TASK_FILES = {"gates": DEFAULT_TASKS, "listings": DEFAULT_LISTING_TASKS}


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m swarmforge.evals", description=__doc__.split("\n\n")[0])
    p.add_argument("--mode", choices=("mock", "live"), required=True)
    p.add_argument("--suite", choices=("all", *SUITES), default="all",
                   help="which suite to run (default: all, listings first)")
    p.add_argument("--tasks", help="task file for the one suite chosen with --suite (default: the "
                                   "fixed set). Keep private product facts outside the repository.")
    p.add_argument("--baseline", help="baseline JSON to compare against (one score per suite)")
    p.add_argument("--update-baseline", action="store_true",
                   help="write these scores to --baseline, only if none is lower")
    p.add_argument("--budget-usd", type=float, help="live mode only: spend limit for this whole run")
    p.add_argument("--json", dest="json_out", help="write the full result to this file")
    return p


def _in_ci(env: Mapping[str, str]) -> bool:
    return any(env.get(k, "").strip().lower() in {"1", "true", "yes"} for k in ("CI", "GITHUB_ACTIONS"))


def _gate_table(summary: dict) -> str:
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
    lines.append("gates score {:.4f}  ({})  tasks run {}/{}  cost ${:.4f}".format(
        summary["score"], ", ".join(f"{_SHORT[m]} {summary['metrics'][m]:.3f}" for m in METRICS),
        summary["tasks_run"], summary["tasks_run"] + summary["tasks_skipped"], summary["cost_usd"]))
    return "\n".join(lines)


def _listing_table(summary: dict) -> str:
    lines = [f"{'task':26} {'status':13} {'score':>6} {'cost $':>9} {'secs':>6}  failed checks"]
    for r in summary["tasks"]:
        if r["skipped"]:
            lines.append(f"{r['id'][:26]:26} {'skipped':13} {'-':>6} {0:9.4f} {0:6.2f}")
            continue
        failed = [_LISTING_SHORT[c] for c in CHECKS if not r["metrics"][c]]
        score = sum(r["metrics"][c] for c in CHECKS) / len(CHECKS)
        lines.append(f"{r['id'][:26]:26} {r['status']:13} {score:6.3f} {r['cost_usd']:9.4f} "
                     f"{r['seconds']:6.2f}  {', '.join(failed) or '-'}")
    lines.append("listings score {:.4f}  tasks run {}/{}  needs review {}  cost ${:.4f}".format(
        summary["score"], summary["tasks_run"], summary["tasks_run"] + summary["tasks_skipped"],
        summary["needs_review"], summary["cost_usd"]))
    lines.append("  " + ", ".join(f"{_LISTING_SHORT[c]} {summary['metrics'][c]:.3f}" for c in CHECKS))
    return "\n".join(lines)


def _table(name: str, summary: dict) -> str:
    text = _listing_table(summary) if name == "listings" else _gate_table(summary)
    if summary["stopped_reason"]:
        text += f"\nstopped early: {summary['stopped_reason']}"
    return text


def _suite_doc(summary: dict) -> dict:
    return {"score": summary["score"], "metrics": summary["metrics"],
            "tasks": {r["id"]: r["metrics"] for r in summary["tasks"]}}


def _write_json(path: str | Path, doc: dict) -> None:
    Path(path).write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n")


def _worst_case(ledger: SpendLedger) -> dict[str, float]:
    per = ledger.per_call_reservation()
    return {"listings": per * LISTING_CALLS, "gates": per * calls_per_run(len(DEFAULT_EXPERTS))}


def _live_setup(args, env: Mapping[str, str], llm: LLM | None, suites, out) -> tuple[LLM, SpendLedger] | str:
    """The live model and its in-memory ledger, or the reason live mode refuses to run."""
    if _in_ci(env):
        return "Live evaluations never run in CI."
    if not env.get("ANTHROPIC_API_KEY"):
        return "Live mode needs ANTHROPIC_API_KEY in the environment."
    if args.budget_usd is None:
        return "Live mode needs --budget-usd: the most this run may spend."
    if not 0 < args.budget_usd <= 1_000:
        return "--budget-usd must be more than 0 and at most 1000."
    try:
        s = load_settings(env)  # SWARMFORGE_MODEL / _EFFORT / _MAX_TOKENS_PER_CALL defaults
    except ConfigError as e:
        return f"Invalid settings: {e}"
    ledger = SpendLedger(daily_limit_usd=args.budget_usd, model=s.model,
                         max_tokens_per_call=s.max_tokens_per_call, assume_fallback=s.refusal_fallback)
    worst = _worst_case(ledger)
    print(f"live: model {s.model}, effort {s.effort}, {s.max_tokens_per_call} tokens per call; worst case "
          + ", ".join(f"${worst[n]:.2f} per {n} task" for n in suites)
          + f"; limit ${args.budget_usd:.2f}", file=out)
    if llm is None:
        from ..llm import ClaudeLLM
        try:
            llm = ClaudeLLM(model=s.model, effort=s.effort, max_tokens=s.max_tokens_per_call,
                            refusal_fallback=s.refusal_fallback)
        except ImportError:
            return "Live mode needs the anthropic package, which is not installed."
    return llm, ledger


def _compare(name: str, summary: dict, base: dict | None, base_path: Path, out) -> int:
    """0 = keeps up (or no baseline yet), 1 = lower or incomplete, 2 = not comparable."""
    if not summary["complete"]:
        print(f"{name}: not every task ran, so this score cannot be compared with the baseline.", file=out)
        return 1
    entry = (base or {}).get("suites", {}).get(name)
    if entry is None:
        print(f"{name}: no baseline at {base_path} yet.", file=out)
        return 0
    try:
        base_score, base_ids = float(entry["score"]), set(entry["tasks"])
    except (KeyError, TypeError, ValueError):
        print(f"{name}: the baseline entry is unreadable.", file=out)
        return 2
    if base_ids != {r["id"] for r in summary["tasks"]}:
        print(f"{name}: the baseline was made on other tasks. Not comparable.", file=out)
        return 2
    if summary["score"] < base_score - EPS:
        print(f"{name}: LOWER than the baseline: {summary['score']:.4f} < {base_score:.4f}. "
              "Do not keep this change.", file=out)
        return 1
    if summary["score"] > base_score + EPS:
        print(f"{name}: improved on the baseline: {summary['score']:.4f} > {base_score:.4f}.", file=out)
    else:
        print(f"{name}: same as the baseline: {summary['score']:.4f}.", file=out)
    return 0


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None,
         llm: LLM | None = None, out=None) -> int:
    """`llm` replaces the live model (tests only); it is ignored in mock mode."""
    env = os.environ if env is None else env
    out = out or sys.stdout
    args = _parser().parse_args(argv)
    if args.update_baseline and not args.baseline:
        print("--update-baseline needs --baseline PATH.", file=out)
        return 2
    suites = SUITES if args.suite == "all" else (args.suite,)
    if args.tasks and len(suites) > 1:
        print("--tasks needs --suite listings or --suite gates: each suite has its own task file.", file=out)
        return 2
    loaders = {"gates": load_tasks, "listings": load_listing_tasks}
    tasks = {}
    for name in suites:
        try:
            tasks[name] = loaders[name](args.tasks or DEFAULT_TASK_FILES[name])
        except TaskFileError as e:
            print(str(e), file=out)
            return 2

    base_path = Path(args.baseline) if args.baseline else None
    base = None
    if base_path is not None and base_path.exists():
        try:
            base = json.loads(base_path.read_text())
            if not isinstance(base.get("suites"), dict):
                raise ValueError("no suites")
        except (OSError, ValueError, AttributeError):
            print(f"Baseline {base_path} is unreadable.", file=out)
            return 2
        if base.get("mode") != args.mode:
            print(f"Baseline is from {base.get('mode')} mode; this run is {args.mode} mode. Not comparable.",
                  file=out)
            return 2

    ledger = None
    if args.mode == "live":
        setup = _live_setup(args, env, llm, suites, out)
        if isinstance(setup, str):
            print(f"Refused: {setup}", file=out)
            return 2
        llm, ledger = setup

    results: dict[str, dict] = {}
    for name in suites:
        if name == "listings":
            model = ScriptedListingLLM.for_tasks(tasks[name]) if args.mode == "mock" else llm
            results[name] = run_listing_suite(model, tasks[name], ledger=ledger)
        else:
            model = ScriptedLLM.for_tasks(tasks[name]) if args.mode == "mock" else llm
            results[name] = run_suite(model, tasks[name], ledger=ledger)
        print(_table(name, results[name]), file=out)
        if args.mode == "mock":
            print(MOCK_NOTES[name], file=out)
    doc = {"mode": args.mode, "suites": results}
    if args.json_out:
        _write_json(args.json_out, doc)

    rc = 0
    if not results.get("listings", {}).get("within_reservation", True):
        print("Spend accounting failed on a listing task: a call charged more than it reserved, "
              "or a reservation was not released.", file=out)
        rc = 1
    if base_path is None:
        return rc
    codes = [_compare(name, results[name], base, base_path, out) for name in suites]
    rc = max([rc, *codes])

    if args.update_baseline:
        if rc != 0:
            print("Baseline not updated: a suite is lower, incomplete or not comparable.", file=out)
        else:
            doc_out = base or {"mode": args.mode, "suites": {}}
            doc_out["mode"] = args.mode
            doc_out["note"] = ("Mock mode measures the pipeline and the scorers, not model quality."
                               if args.mode == "mock" else "Live mode scores a real model on these tasks.")
            for name in suites:
                doc_out["suites"][name] = _suite_doc(results[name])
            _write_json(base_path, doc_out)
            print(f"Baseline written to {base_path}.", file=out)
    return rc


if __name__ == "__main__":
    sys.exit(main())
