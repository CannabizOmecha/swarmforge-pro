"""Daily spend cap for paid model calls.

How the cap works:
- Before a run starts, the worst-case cost of the whole run (every call using
  its full token allowance) is reserved. The run is refused if that reservation
  does not fit in what is left of today's limit (UTC day).
- After each call, the actual token usage is charged and the reservation shrinks.
- Only one run is in flight at a time, so actual spend can exceed the limit by
  at most one call's server-side fallback re-run.

Surviving restarts (live mode):
- The ledger is written to a file after every change (atomic replace, fsync,
  SHA-256 checksum), so a restart keeps today's spend.
- A reservation still open when the process stopped is counted as spent on the
  next start: the money may already be gone, and nobody can say how much.
- It fails closed. If the file is missing, unreadable, fails its checksum, or
  cannot be written, no new run starts until a person looks at it. A missing
  file is created only by an explicit initialise step (POST /engine/ledger with
  the API key), never silently. On a host whose disk is wiped on restart
  (Render's free plan), that means each restart needs the owner to initialise
  again before the next paid run: a person stays in the loop instead of the
  cap quietly resetting.
- One process per ledger file. Render runs one (WEB_CONCURRENCY=1).

Set a spend limit in the Anthropic Console as well: it is the only cap this
code cannot reset.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .llm import Usage

# USD per million tokens: (input, output). Unknown models are priced at the
# most expensive current rate so the cap errs on the side of stopping early.
PRICES: dict[str, tuple[float, float]] = {
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
    "demo": (0.0, 0.0),
}
CONSERVATIVE_PRICE = (10.0, 50.0)
CACHE_READ_FACTOR = 0.1
CACHE_WRITE_FACTOR = 1.25
# Assumed prompt size per call when reserving; real prompts here are far smaller.
RESERVED_INPUT_TOKENS = 20_000


def price_for(model: str) -> tuple[float, float]:
    return PRICES.get(model, CONSERVATIVE_PRICE)


def cost_of(usage: Usage) -> float:
    inp, out = CONSERVATIVE_PRICE if usage.fallback else price_for(usage.model)
    return (
        usage.input_tokens * inp
        + usage.cache_read_tokens * inp * CACHE_READ_FACTOR
        + usage.cache_write_tokens * inp * CACHE_WRITE_FACTOR
        + usage.output_tokens * out
    ) / 1_000_000


class BudgetExceeded(RuntimeError):
    pass


class LedgerUnavailable(RuntimeError):
    """The persisted ledger cannot be trusted, so no paid run may start."""


class LedgerExists(RuntimeError):
    pass


class LedgerStoreError(RuntimeError):
    pass


LEDGER_VERSION = 1


def _canonical(state: dict) -> bytes:
    return json.dumps(state, sort_keys=True, separators=(",", ":")).encode()


class FileLedgerStore:
    """One JSON file holding the ledger state and a checksum of it."""

    def __init__(self, path: str | os.PathLike):
        self.path = Path(path)

    def exists(self) -> bool:
        return self.path.exists()

    def read(self) -> dict:
        try:
            raw = self.path.read_bytes()
        except FileNotFoundError:
            raise LedgerStoreError("the spend ledger file is missing") from None
        except OSError as e:
            raise LedgerStoreError(f"the spend ledger file cannot be read ({type(e).__name__})") from None
        try:
            doc = json.loads(raw)
            state = doc["state"]
            ok = (doc.get("version") == LEDGER_VERSION and isinstance(state, dict)
                  and doc.get("sha256") == hashlib.sha256(_canonical(state)).hexdigest())
            day = state["day"]
            spent, reserved, runs = float(state["spent"]), float(state["reserved"]), int(state["runs"])
        except (ValueError, KeyError, TypeError):
            raise LedgerStoreError("the spend ledger file is damaged") from None
        if not ok:
            raise LedgerStoreError("the spend ledger file failed its checksum")
        if not isinstance(day, str) or min(spent, reserved, runs) < 0 or not all(
                map(lambda v: v == v and v != float("inf"), (spent, reserved))):
            raise LedgerStoreError("the spend ledger file holds impossible values")
        return {"day": day, "spent": spent, "reserved": reserved, "runs": runs}

    def write(self, state: dict) -> None:
        doc = {"version": LEDGER_VERSION, "state": state,
               "sha256": hashlib.sha256(_canonical(state)).hexdigest()}
        data = json.dumps(doc, sort_keys=True, indent=2).encode()
        directory = self.path.parent
        fd, tmp = tempfile.mkstemp(prefix=".ledger-", dir=directory)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        try:  # make the rename itself durable
            dir_fd = os.open(directory, os.O_RDONLY)
        except OSError:
            return
        try:
            os.fsync(dir_fd)
        except OSError:
            pass
        finally:
            os.close(dir_fd)


@dataclass
class SpendLedger:
    daily_limit_usd: float
    model: str
    max_tokens_per_call: int
    clock: callable = time.time
    _day: str = ""
    _spent: float = 0.0
    _reserved: float = 0.0
    _runs: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock)
    # None keeps the ledger in memory only (tests, demo mode: no money involved).
    store: FileLedgerStore | None = None
    problem: str | None = None  # why the persisted ledger cannot be used, if it cannot
    recovered_usd: float = 0.0  # open reservations folded into spend at start-up

    def __post_init__(self) -> None:
        if self.store is None:
            return
        if not self.store.exists():
            self.problem = ("The spend ledger has not been set up on this server yet. "
                            "Initialise it (POST /engine/ledger with the API key) before a paid run.")
            return
        try:
            self._load(self.store.read())
            if self._reserved > 0:
                # The process stopped mid-run: assume the reserved money was spent.
                self.recovered_usd = self._reserved
                self._spent += self._reserved
                self._reserved = 0.0
            self._roll()
            self.store.write(self._dump())
        except (LedgerStoreError, OSError) as e:
            self.problem = self._problem_text(e)

    # ---- persistence --------------------------------------------------------
    @staticmethod
    def _problem_text(e: Exception) -> str:
        detail = str(e) if isinstance(e, LedgerStoreError) else f"it could not be saved ({type(e).__name__})"
        return (f"Paid runs are paused because {detail}. Check the file at the "
                "SWARMFORGE_SPEND_LEDGER_PATH location before running again.")

    def _load(self, state: dict) -> None:
        self._day, self._spent = state["day"], state["spent"]
        self._reserved, self._runs = state["reserved"], state["runs"]

    def _dump(self) -> dict:
        return {"day": self._day, "spent": round(self._spent, 6),
                "reserved": round(self._reserved, 6), "runs": self._runs}

    def _commit(self, strict: bool) -> None:
        """Write the new state. strict: refuse on failure; else record the problem."""
        if self.store is None:
            return
        try:
            self.store.write(self._dump())
        except OSError as e:
            self.problem = self._problem_text(e)
            if strict:
                raise LedgerUnavailable(self.problem) from None

    def _check_usable(self) -> None:
        if self.problem is not None:
            raise LedgerUnavailable(self.problem)

    def initialise(self) -> None:
        """Create the ledger file. Refuses if one is already there."""
        if self.store is None:
            return
        with self._lock:
            if self.store.exists():
                raise LedgerExists("A spend ledger already exists; it was not changed.")
            self.store.path.parent.mkdir(parents=True, exist_ok=True)
            self._day, self._spent, self._reserved, self._runs = self._today(), 0.0, 0.0, 0
            self.store.write(self._dump())
            self.problem = None

    def _today(self) -> str:
        return datetime.fromtimestamp(self.clock(), tz=timezone.utc).strftime("%Y-%m-%d")

    def _roll(self) -> None:
        day = self._today()
        if day != self._day:
            self._day, self._spent, self._runs = day, 0.0, 0

    def per_call_reservation(self) -> float:
        inp, out = price_for(self.model)
        return (RESERVED_INPUT_TOKENS * inp + self.max_tokens_per_call * out) / 1_000_000

    def reserve(self, calls: int) -> float:
        """Reserve the worst case for `calls` calls, or raise BudgetExceeded."""
        amount = calls * self.per_call_reservation()
        with self._lock:
            self._check_usable()
            self._roll()
            if self._spent + self._reserved + amount > self.daily_limit_usd + 1e-9:
                raise BudgetExceeded(
                    f"A run can cost up to ${amount:.2f}; ${self.remaining_locked():.2f} of today's "
                    f"${self.daily_limit_usd:.2f} limit is left."
                )
            before = (self._reserved, self._runs)
            self._reserved += amount
            self._runs += 1
            try:
                self._commit(strict=True)
            except LedgerUnavailable:
                self._reserved, self._runs = before
                raise
            return amount

    def charge(self, usage: Usage, reservation_share: float) -> float:
        cost = cost_of(usage)
        with self._lock:
            self._roll()
            self._spent += cost
            self._reserved = max(0.0, self._reserved - reservation_share)
            self._commit(strict=False)  # never lose a charge; a failed write pauses new runs
        return cost

    def release(self, amount: float) -> None:
        with self._lock:
            self._reserved = max(0.0, self._reserved - amount)
            self._commit(strict=False)

    def remaining_locked(self) -> float:
        return max(0.0, self.daily_limit_usd - self._spent - self._reserved)

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            self._roll()
            return {
                "day_utc": self._day,
                "daily_limit_usd": round(self.daily_limit_usd, 2),
                "spent_usd": round(self._spent, 4),
                "reserved_usd": round(self._reserved, 4),
                "remaining_usd": round(self.remaining_locked(), 4),
                "runs_today": self._runs,
                "persisted": self.store is not None,
                "usable": self.problem is None,
                "problem": self.problem,
                "recovered_at_start_usd": round(self.recovered_usd, 4),
            }
