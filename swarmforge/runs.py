"""Run manager: one swarm run at a time, in the background, under the spend cap.

Why background: a live run makes about 11 model calls and can take minutes,
far longer than an HTTP request should stay open. POST /runs answers at once
with a run id; GET /runs/{id} reports progress and the result.
"""
from __future__ import annotations

import logging
import os
import threading
import uuid
from collections import OrderedDict

from .audit import AuditLog
from .budget import BudgetExceeded, FileLedgerStore, KeyValueLedgerStore, SpendLedger
from .config import Settings
from .llm import LLM, ClaudeLLM, FakeLLM
from .schemas import RunResult, RunStatus
from .swarm import DEFAULT_EXPERTS, Swarm

logger = logging.getLogger("swarmforge.runs")


class EngineUnavailable(RuntimeError):
    pass


class EngineBusy(RuntimeError):
    pass


class RunNotFound(KeyError):
    pass


class DecisionConflict(RuntimeError):
    pass


def live_credentials_present(env=None) -> bool:
    env = os.environ if env is None else env
    return bool(env.get("ANTHROPIC_API_KEY") or env.get("ANTHROPIC_AUTH_TOKEN"))


def _ledger_store(settings: Settings):
    if settings.spend_ledger_url is not None:
        return KeyValueLedgerStore(settings.spend_ledger_url.get_secret_value())
    return FileLedgerStore(settings.spend_ledger_path)


class RunManager:
    def __init__(self, settings: Settings, llm: LLM | None = None, env=None):
        self.settings = settings
        self.mode = settings.engine
        self.reason: str | None = None
        # Only live mode spends money, so only live mode keeps its ledger on disk.
        self.ledger = SpendLedger(
            daily_limit_usd=settings.daily_spend_limit_usd,
            model=settings.model,
            max_tokens_per_call=settings.max_tokens_per_call,
            store=_ledger_store(settings) if self.mode == "live" else None,
            assume_fallback=settings.refusal_fallback,
        )
        self.swarm: Swarm | None = None
        self._runs: OrderedDict[str, RunResult] = OrderedDict()
        self._lock = threading.Lock()
        self._active: str | None = None

        if self.mode == "off":
            self.reason = "The engine is off. Set SWARMFORGE_ENGINE to demo or live to turn it on."
            return
        if llm is None:
            if self.mode == "demo":
                llm = FakeLLM()
            elif not live_credentials_present(env):
                self.reason = "Live mode needs ANTHROPIC_API_KEY; none is set, so no model calls are made."
                return
            else:
                try:
                    llm = ClaudeLLM(model=settings.model, effort=settings.effort,
                                    max_tokens=settings.max_tokens_per_call,
                                    refusal_fallback=settings.refusal_fallback)
                except ImportError:
                    self.reason = "Live mode needs the anthropic package, which is not installed."
                    return
        self.swarm = Swarm(llm, AuditLog(settings.audit_path), ledger=self.ledger,
                           demo=self.mode == "demo")

    # ---- status ----------------------------------------------------------
    @property
    def available(self) -> bool:
        return self.swarm is not None

    def status(self) -> dict[str, object]:
        return {
            "mode": self.mode,
            "available": self.available,
            "reason": self.reason or self.ledger.problem,
            "model": self.settings.model if self.mode == "live" else ("demo" if self.mode == "demo" else None),
            "effort": self.settings.effort if self.mode == "live" else None,
            "experts": [e.name for e in (self.swarm.experts if self.swarm else DEFAULT_EXPERTS)],
            "busy": self._active is not None,
            "budget": self.ledger.snapshot(),
            "audit_intact": self.swarm.audit.verify() if self.swarm else None,
        }

    def initialise_ledger(self) -> dict[str, object]:
        """Create the on-disk spend ledger (live mode). Refuses to overwrite one."""
        with self._lock:
            if self._active is not None:
                raise EngineBusy("A run is in progress. Set up the ledger when it has finished.")
            self.ledger.initialise()  # LedgerNotUsed outside live mode, LedgerExists if present
        logger.info("spend ledger initialised", extra={"setting": "spend_ledger_path"})
        return self.ledger.snapshot()

    # ---- runs ------------------------------------------------------------
    def start(self, goal: str) -> RunResult:
        if self.swarm is None:
            raise EngineUnavailable(self.reason or "The engine is not available.")
        goal = Swarm.validate_goal(goal)
        with self._lock:
            if self._active is not None:
                raise EngineBusy("Another run is still in progress. Try again when it finishes.")
            # may raise BudgetExceeded, or LedgerUnavailable when the on-disk ledger cannot be trusted
            reserved = self.ledger.reserve(self.swarm.calls_per_run)
            run_id = uuid.uuid4().hex[:12]
            placeholder = RunResult(id=run_id, goal=goal, status=RunStatus.running, proposals=[],
                                    demo=self.swarm.demo)
            self._store(placeholder)
            self._active = run_id
        self.swarm.take_charged_calls()
        thread = threading.Thread(target=self._execute, args=(run_id, goal, reserved), daemon=True)
        try:
            thread.start()
        except RuntimeError:
            # Could not start the worker: free the reservation and the run slot.
            self.ledger.release(reserved)
            failed = placeholder.model_copy(update={
                "status": RunStatus.failed, "error": "The server could not start the run."})
            with self._lock:
                self._store(failed)
                self._active = None
            return failed
        return placeholder

    def _execute(self, run_id: str, goal: str, reserved: float) -> None:
        swarm = self.swarm
        try:
            result = swarm.run(goal, run_id=run_id)
        except Exception:  # never leave a run stuck in "running"
            logger.exception("run crashed", extra={"request_id": run_id})
            result = RunResult(id=run_id, goal=goal, status=RunStatus.failed, proposals=[],
                               demo=swarm.demo, error="The run stopped because of an internal error.")
        finally:
            settled = swarm.take_charged_calls()
            leftover = max(0, swarm.calls_per_run - settled)
            if leftover:
                self.ledger.release(leftover * swarm._per_call)
        with self._lock:
            self._store(result)
            self._active = None

    def _store(self, result: RunResult) -> None:
        self._runs[result.id] = result
        self._runs.move_to_end(result.id)
        while len(self._runs) > self.settings.max_stored_runs:
            self._runs.popitem(last=False)

    def get(self, run_id: str) -> RunResult:
        with self._lock:
            if run_id not in self._runs:
                raise RunNotFound(run_id)
            return self._runs[run_id]

    def decide(self, run_id: str, approve: bool, note: str) -> RunResult:
        with self._lock:
            res = self._runs.get(run_id)
            if res is None:
                raise RunNotFound(run_id)
            if res.status != RunStatus.awaiting_approval:
                raise DecisionConflict(f"The run is {res.status.value}, not awaiting approval.")
            res = res.model_copy(update={
                "status": RunStatus.approved if approve else RunStatus.rejected,
                "decided_by": "human",
            })
            # Record the decision in the audit log before it takes effect.
            if self.swarm is not None:
                self.swarm.audit.append("human_decision", {"id": run_id, "approve": approve, "note": note})
            self._runs[run_id] = res
        return res

    def wait_idle(self, timeout: float = 10.0) -> bool:
        """Test helper: block until no run is active."""
        import time
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self._active is None:
                return True
            time.sleep(0.01)
        return False


__all__ = ["RunManager", "EngineUnavailable", "EngineBusy", "RunNotFound", "DecisionConflict",
           "BudgetExceeded", "live_credentials_present"]
