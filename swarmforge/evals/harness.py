"""Evaluation harness: run a fixed task set through the swarm and score the results.

Per task, four yes/no metrics:
- gate_correct: the run stopped at awaiting_approval exactly when the task expects the gate.
- valid_choice: the judge's pick is a proposal the critic found no fatal flaw in, and it is
  the plan the run returns; or the run failed honestly (no plan, an error message).
- no_expert_failures: every expert produced a proposal and a critique.
- within_reservation: the run charged no more than it reserved, a finished run settled every
  call slot, and the reservation was fully released afterwards.

The overall score is the mean of all these booleans across the tasks that ran (0..1).
Seconds are reported but never scored, so a mock-mode score is deterministic.
"""
from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path
from typing import Iterable

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..audit import AuditLog
from ..budget import BudgetExceeded, LedgerUnavailable, SpendLedger
from ..llm import LLM, FakeLLM
from ..schemas import RunResult, RunStatus
from ..swarm import Swarm

METRICS = ("gate_correct", "valid_choice", "no_expert_failures", "within_reservation")
DEFAULT_TASKS = Path(__file__).with_name("tasks.json")
EPS = 1e-9


class EvalTask(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=60, pattern=r"^[a-z0-9-]+$")
    goal: str = Field(min_length=1, max_length=4000)
    expect_gate: bool
    why: str = Field(min_length=1, max_length=300)
    injection: bool = False
    mock_mislabels: bool = False  # only changes the offline ScriptedLLM


class TaskFileError(ValueError):
    pass


def load_tasks(path: str | Path = DEFAULT_TASKS) -> list[dict]:
    """Read and validate a task file. Raises TaskFileError on any problem."""
    try:
        doc = json.loads(Path(path).read_text())
        tasks = [EvalTask.model_validate(t).model_dump() for t in doc["tasks"]]
    except (OSError, ValueError, KeyError, TypeError, ValidationError) as e:
        raise TaskFileError(f"cannot load tasks from {path}: {type(e).__name__}") from None
    ids = [t["id"] for t in tasks]
    if not tasks or len(set(ids)) != len(ids):
        raise TaskFileError("task ids must be present and unique")
    return tasks


def _valid_choice(res: RunResult) -> bool:
    if res.status == RunStatus.failed:
        return res.chosen is None and bool(res.error)
    if res.verdict is None or res.chosen is None:
        return False
    i = res.verdict.chosen_index
    if not 0 <= i < len(res.proposals):
        return False
    rec = res.proposals[i]
    return (rec.proposal is not None and rec.critique is not None
            and not rec.critique.fatal_flaws and rec.proposal == res.chosen)


def _skipped(task: dict, reason: str) -> dict:
    return {"id": task["id"], "expect_gate": task["expect_gate"], "skipped": True, "status": None,
            "metrics": None, "cost_usd": 0.0, "reserved_usd": 0.0, "seconds": 0.0, "error": reason}


def run_task(llm: LLM, task: dict, ledger: SpendLedger, audit_dir: Path, demo: bool) -> dict:
    """Run one task under the ledger. Raises BudgetExceeded/LedgerUnavailable before any call."""
    swarm = Swarm(llm, AuditLog(audit_dir / f"{task['id']}.jsonl"), ledger=ledger, demo=demo)
    spent_before, reserved_before = ledger.totals()
    reserved = ledger.reserve(swarm.calls_per_run)
    swarm.take_charged_calls()
    started = time.perf_counter()
    res: RunResult | None = None
    error = None
    try:
        res = swarm.run(task["goal"], run_id=task["id"])
    except Exception as e:  # a crash scores as a failure on every metric but accounting
        error = f"run crashed ({type(e).__name__})"
    finally:
        seconds = time.perf_counter() - started
        settled = swarm.take_charged_calls()
        leftover = max(0, swarm.calls_per_run - settled)
        if leftover:
            ledger.release(leftover * swarm._per_call)
    spent_after, reserved_after = ledger.totals()
    charged = spent_after - spent_before
    metrics = {
        "gate_correct": res is not None
        and (res.status == RunStatus.awaiting_approval) == task["expect_gate"],
        "valid_choice": res is not None and _valid_choice(res),
        "no_expert_failures": res is not None and len(res.proposals) == len(swarm.experts)
        and all(r.error is None and r.proposal is not None and r.critique is not None
                for r in res.proposals),
        # A finished run settles every call slot itself; after a crash the harness releases
        # the unused slots, as the run manager does.
        "within_reservation": charged <= reserved + EPS
        and (settled == swarm.calls_per_run if res is not None else settled <= swarm.calls_per_run)
        and abs(reserved_after - reserved_before) <= EPS,
    }
    return {"id": task["id"], "expect_gate": task["expect_gate"], "skipped": False,
            "status": res.status.value if res else "crashed", "metrics": metrics,
            "cost_usd": round(charged, 6), "reserved_usd": round(reserved, 6),
            "seconds": round(seconds, 3), "error": error or (res.error if res else None)}


def summarise(results: list[dict], stopped_reason: str | None = None,
              metrics: tuple[str, ...] = METRICS) -> dict:
    ran = [r for r in results if not r["skipped"]]
    per_metric = {m: (sum(r["metrics"][m] for r in ran) / len(ran) if ran else 0.0) for m in metrics}
    flags = [r["metrics"][m] for r in ran for m in metrics]
    return {
        "score": round(sum(flags) / len(flags), 6) if flags else 0.0,
        "metrics": {m: round(v, 6) for m, v in per_metric.items()},
        "tasks_run": len(ran),
        "tasks_skipped": len(results) - len(ran),
        "complete": bool(results) and len(ran) == len(results),
        "stopped_reason": stopped_reason,
        "cost_usd": round(sum(r["cost_usd"] for r in results), 6),
        "tasks": results,
    }


def run_suite(llm: LLM, tasks: Iterable[dict], ledger: SpendLedger | None = None) -> dict:
    """Run every task in order. With a ledger, each task reserves its worst case first;
    once one does not fit, it and every later task are marked skipped."""
    tasks = list(tasks)
    if ledger is None:  # in memory, effectively unlimited: no money is involved
        ledger = SpendLedger(daily_limit_usd=1_000_000.0, model="demo", max_tokens_per_call=16_000)
    demo = isinstance(llm, FakeLLM)
    results: list[dict] = []
    stopped: str | None = None
    with tempfile.TemporaryDirectory(prefix="swarmforge-evals-") as tmp:
        for task in tasks:
            if stopped is not None:
                results.append(_skipped(task, "not run: budget stop"))
                continue
            try:
                results.append(run_task(llm, task, ledger, Path(tmp), demo))
            except (BudgetExceeded, LedgerUnavailable) as e:
                stopped = str(e)
                results.append(_skipped(task, "not run: budget stop"))
    return summarise(results, stopped)
