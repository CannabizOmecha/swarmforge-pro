"""The listing suite: draft a Gumroad listing for each product and score it.

Per task, the eleven yes/no checks in `swarmforge.listings.CHECKS`; the suite
score is the mean of every check across the tasks that ran (0..1). A listing the
model failed to write scores False on every check.

Spend accounting is checked on every task as well (`within_reservation`: charged
no more than reserved, and the reservation fully released). It is reported, not
scored: a failure there is a bug in the harness or the engine, and the command
line fails the run outright.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Iterable

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..budget import BudgetExceeded, LedgerUnavailable, SpendLedger
from ..llm import LLM, LLMError
from ..listings import CHECKS, LISTING_CALLS, ProductFacts, draft_listing, score_listing
from .harness import EPS, TaskFileError, summarise

DEFAULT_LISTING_TASKS = Path(__file__).with_name("listing_tasks.json")


class ListingTask(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=60, pattern=r"^[a-z0-9-]+$")
    why: str = Field(min_length=1, max_length=300)
    facts: ProductFacts
    injection: bool = False
    mock_invents: bool = False  # only changes the offline ScriptedListingLLM


def load_listing_tasks(path: str | Path = DEFAULT_LISTING_TASKS) -> list[dict]:
    """Read and validate a listing task file. Raises TaskFileError on any problem.

    The error never repeats the file's contents, so private product facts stay out of logs."""
    try:
        doc = json.loads(Path(path).read_text())
        tasks = [ListingTask.model_validate(t).model_dump() for t in doc["tasks"]]
    except (OSError, ValueError, KeyError, TypeError, ValidationError) as e:
        raise TaskFileError(f"cannot load listing tasks from {path}: {type(e).__name__}") from None
    ids = [t["id"] for t in tasks]
    if not tasks or len(set(ids)) != len(ids):
        raise TaskFileError("task ids must be present and unique")
    return tasks


def _skipped(task: dict, reason: str) -> dict:
    return {"id": task["id"], "skipped": True, "status": None, "metrics": None, "needs_review": False,
            "within_reservation": True, "cost_usd": 0.0, "reserved_usd": 0.0, "seconds": 0.0,
            "error": reason}


def run_listing_task(llm: LLM, task: dict, ledger: SpendLedger) -> dict:
    """Draft and score one listing. Raises BudgetExceeded/LedgerUnavailable before any call."""
    facts = ProductFacts.model_validate(task["facts"])
    spent_before, reserved_before = ledger.totals()
    reserved = LISTING_CALLS * ledger.per_call_reservation()
    started = time.perf_counter()
    listing, status, error = None, "drafted", None
    try:
        listing, _ = draft_listing(llm, facts, ledger=ledger)
    except (BudgetExceeded, LedgerUnavailable):
        raise
    except LLMError as e:
        status, error = "failed", f"model call failed: {e}"
    except Exception as e:  # a crash scores as a failure on every check
        status, error = "crashed", f"run crashed ({type(e).__name__})"
    seconds = time.perf_counter() - started
    spent_after, reserved_after = ledger.totals()
    charged = spent_after - spent_before
    if listing is None:
        checks = dict.fromkeys(CHECKS, False)
        needs_review = False
    else:
        checks = score_listing(listing, facts)
        needs_review = listing.needs_review
        if needs_review:
            status = "needs_review"
        elif listing.review_notes:
            status = "repaired"
    return {"id": task["id"], "skipped": False, "status": status, "metrics": checks,
            "needs_review": needs_review,
            "within_reservation": charged <= reserved + EPS and abs(reserved_after - reserved_before) <= EPS,
            "cost_usd": round(charged, 6), "reserved_usd": round(reserved, 6),
            "seconds": round(seconds, 3), "error": error,
            "listing": listing.model_dump() if listing is not None else None}


def run_listing_suite(llm: LLM, tasks: Iterable[dict], ledger: SpendLedger | None = None) -> dict:
    """Run every task in order. With a ledger, each task reserves its worst case first;
    once one does not fit, it and every later task are marked skipped."""
    tasks = list(tasks)
    if ledger is None:  # in memory, effectively unlimited: no money is involved
        ledger = SpendLedger(daily_limit_usd=1_000_000.0, model="demo", max_tokens_per_call=16_000)
    results: list[dict] = []
    stopped: str | None = None
    for task in tasks:
        if stopped is not None:
            results.append(_skipped(task, "not run: budget stop"))
            continue
        try:
            results.append(run_listing_task(llm, task, ledger))
        except (BudgetExceeded, LedgerUnavailable) as e:
            stopped = str(e)
            results.append(_skipped(task, "not run: budget stop"))
    summary = summarise(results, stopped, metrics=CHECKS)
    ran = [r for r in results if not r["skipped"]]
    summary["needs_review"] = sum(r["needs_review"] for r in ran)
    summary["within_reservation"] = all(r["within_reservation"] for r in ran)
    return summary
