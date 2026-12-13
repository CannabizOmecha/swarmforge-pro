"""Daily spend cap for paid model calls.

How the cap works:
- Before a run starts, the worst-case cost of the whole run (every call using
  its full token allowance) is reserved. The run is refused if that reservation
  does not fit in what is left of today's limit (UTC day).
- After each call, the actual token usage is charged and the reservation shrinks.
- Each call is reserved at the higher of the model's price and the most
  expensive current price when the refusal fallback is on, since any call may
  be served by the fallback model. Model outputs are length-bounded so prompts
  stay near the reserved input size.
- A call that fails in a way that may still have been billed (timeout, dropped
  connection, 5xx, unexpected response) is charged its full reservation.

Surviving restarts (live mode):
- The ledger is written to a file after every change (atomic replace, fsync,
  SHA-256 checksum), so a restart keeps today's spend.
- A reservation still open when the process stopped is counted as spent on the
  next start: the money may already be gone, and nobody can say how much.
- It fails closed. If the file is missing, unreadable, fails its checksum, or
  cannot be written, no new run starts until a person looks at it. A missing
  file is created only by an explicit initialise step (POST /engine/ledger with
  the API key), never silently. On a host whose disk is wiped on restart
  (Render's free plan), the spend since the last save is unknown, so setting
  the ledger up again counts the rest of that UTC day as already spent: paid
  runs resume at the next UTC midnight. A restart can never buy a fresh $5.
- One process per ledger file, enforced with an exclusive file lock where the
  platform supports it (Linux, macOS).
- Instead of a file, the ledger can live in a Redis-compatible key-value store
  (SWARMFORGE_SPEND_LEDGER_URL, e.g. Render Key Value), so restarts and deploys
  of the web service don't wipe it. Writes are compare-and-set on a generation
  number, so a second process that changes the record makes the other one
  pause instead of overwriting it. If the store can't be reached, or its record
  is missing (Render's free store keeps data in memory only), paid runs pause
  exactly as with a missing file.

Set a spend limit in the Anthropic Console as well: it is the only cap this
code cannot reset.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading

try:  # exclusive lock so two processes never share one ledger file
    import fcntl
except ImportError:  # Windows: no fcntl; run one process per ledger file
    fcntl = None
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


class LedgerNotUsed(RuntimeError):
    pass


LEDGER_EXISTS_HELP = (
    "A spend ledger already exists and was not changed. If paid runs are paused because it "
    "is damaged or could not be saved, restart the service; if it is still damaged after a "
    "restart, delete the file and set the ledger up again (the rest of that day then counts "
    "as spent).")


class LedgerStoreError(RuntimeError):
    pass


class LedgerWriteError(OSError):
    """A key-value write failed or lost a compare-and-set race."""


LEDGER_VERSION = 1


def _canonical(state: dict) -> bytes:
    return json.dumps(state, sort_keys=True, separators=(",", ":")).encode()


def render_ledger_doc(state: dict, generation: int | None = None) -> bytes:
    doc = {"version": LEDGER_VERSION, "state": state,
           "sha256": hashlib.sha256(_canonical(state)).hexdigest()}
    if generation is not None:
        doc["generation"] = generation
    return json.dumps(doc, sort_keys=True, indent=2).encode()


def parse_ledger_doc(raw: bytes | str) -> tuple[dict, int | None]:
    """Validate a stored ledger. Returns (state, generation) or raises LedgerStoreError."""
    try:
        doc = json.loads(raw)
        state = doc["state"]
        ok = (doc.get("version") == LEDGER_VERSION and isinstance(state, dict)
              and doc.get("sha256") == hashlib.sha256(_canonical(state)).hexdigest())
        day = state["day"]
        spent, reserved, runs = float(state["spent"]), float(state["reserved"]), int(state["runs"])
        generation = doc.get("generation")
        if generation is not None and not isinstance(generation, int):
            raise TypeError
    except (ValueError, KeyError, TypeError):
        raise LedgerStoreError("the spend ledger record is damaged") from None
    if not ok:
        raise LedgerStoreError("the spend ledger record failed its checksum")
    if not isinstance(day, str) or min(spent, reserved, runs) < 0 or not all(
            map(lambda v: v == v and v != float("inf"), (spent, reserved))):
        raise LedgerStoreError("the spend ledger record holds impossible values")
    return {"day": day, "spent": spent, "reserved": reserved, "runs": runs}, generation


class FileLedgerStore:
    """One JSON file holding the ledger state and a checksum of it."""

    def __init__(self, path: str | os.PathLike):
        self.path = Path(path)
        self._lock_fd: int | None = None

    def acquire_process_lock(self) -> bool:
        """Hold an exclusive lock for this process's lifetime. False if another process has it."""
        if fcntl is None or self._lock_fd is not None:
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(f"{self.path}.lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        self._lock_fd = fd
        return True

    def release_process_lock(self) -> None:
        if self._lock_fd is not None:
            os.close(self._lock_fd)  # closing the descriptor drops the flock
            self._lock_fd = None

    hint = "Check the file at the SWARMFORGE_SPEND_LEDGER_PATH location"

    def prepare(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def exists(self) -> bool:
        return self.path.exists()

    def read(self) -> dict:
        try:
            raw = self.path.read_bytes()
        except FileNotFoundError:
            raise LedgerStoreError("the spend ledger file is missing") from None
        except OSError as e:
            raise LedgerStoreError(f"the spend ledger file cannot be read ({type(e).__name__})") from None
        return parse_ledger_doc(raw)[0]

    def write(self, state: dict) -> None:
        data = render_ledger_doc(state)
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


class KeyValueLedgerStore:
    """The ledger in a Redis-compatible store (e.g. Render Key Value).

    Every write is a compare-and-set on a generation number: if anything else
    changed the record since this process last read or wrote it, the write is
    refused and the ledger pauses paid runs rather than overwrite another
    process's spend.
    """

    hint = "Check the key-value store at SWARMFORGE_SPEND_LEDGER_URL"

    def __init__(self, url: str, key: str = "swarmforge:spend-ledger", client=None):
        if client is None:
            import redis  # lazy: only needed when this store is configured
            client = redis.Redis.from_url(url, socket_timeout=5, socket_connect_timeout=5)
        self.client, self.key = client, key
        self._generation: int | None = None

    def acquire_process_lock(self) -> bool:
        return True  # compare-and-set does the job of the file lock

    def release_process_lock(self) -> None:
        pass

    def prepare(self) -> None:
        pass

    def exists(self) -> bool:
        try:
            return bool(self.client.exists(self.key))
        except Exception as e:  # connection, auth, timeout
            raise LedgerStoreError(f"the spend ledger store cannot be reached ({type(e).__name__})") from None

    def read(self) -> dict:
        try:
            raw = self.client.get(self.key)
        except Exception as e:
            raise LedgerStoreError(f"the spend ledger store cannot be reached ({type(e).__name__})") from None
        if raw is None:
            raise LedgerStoreError("the spend ledger record is missing from the store")
        state, generation = parse_ledger_doc(raw)
        self._generation = generation or 0
        return state

    def write(self, state: dict) -> None:
        expected = self._generation
        try:
            with self.client.pipeline() as pipe:
                pipe.watch(self.key)
                raw = pipe.get(self.key)
                current = None if raw is None else (parse_ledger_doc(raw)[1] or 0)
                if current != expected:
                    raise LedgerWriteError(
                        "another process changed the spend ledger record" if raw is not None
                        else "the spend ledger record disappeared from the store")
                new = (expected or 0) + 1
                pipe.multi()
                pipe.set(self.key, render_ledger_doc(state, new))
                pipe.execute()
        except LedgerWriteError:
            raise
        except LedgerStoreError as e:
            raise LedgerWriteError(str(e)) from None
        except Exception as e:  # WatchError (lost a race), connection errors, timeouts
            raise LedgerWriteError(f"the spend ledger store write failed ({type(e).__name__})") from None
        self._generation = new

    def create(self, state: dict) -> None:
        """Write the first record. Refuses if one already exists."""
        try:
            created = self.client.set(self.key, render_ledger_doc(state, 1), nx=True)
        except Exception as e:
            raise LedgerWriteError(f"the spend ledger store write failed ({type(e).__name__})") from None
        if not created:
            raise LedgerExists(LEDGER_EXISTS_HELP)
        self._generation = 1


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
    store: "FileLedgerStore | KeyValueLedgerStore | None" = None
    problem: str | None = None  # why the persisted ledger cannot be used, if it cannot
    recovered_usd: float = 0.0  # open reservations folded into spend at start-up
    # Price every reserved call as if the (dearer) fallback model might serve it.
    assume_fallback: bool = False

    def __post_init__(self) -> None:
        if self.store is None:
            return
        try:
            locked = self.store.acquire_process_lock()
        except OSError as e:
            self.problem = self._problem_text(e, self.store)
            return
        if not locked:
            self.problem = ("Paid runs are paused because another process is using the same "
                            "spend ledger file. Run one server process per ledger.")
            return
        try:
            present = self.store.exists()
        except LedgerStoreError as e:
            self.problem = self._problem_text(e, self.store)
            return
        if not present:
            self.problem = ("The spend ledger has not been set up on this server yet. "
                            "Initialise it (POST /engine/ledger with the API key) before a paid run.")
            return
        try:
            self._load(self.store.read())
            recovered, self._reserved = self._reserved, 0.0
            self._roll()
            if recovered > 0:
                # The process stopped mid-run: assume the reserved money was spent,
                # and count it today even if the saved day has since ended.
                self.recovered_usd = recovered
                self._spent += recovered
            self.store.write(self._dump())
        except (LedgerStoreError, OSError) as e:
            self.problem = self._problem_text(e, self.store)

    def close(self) -> None:
        """Release the ledger file for another process (tests, clean shutdown)."""
        if self.store is not None:
            self.store.release_process_lock()

    # ---- persistence --------------------------------------------------------
    @staticmethod
    def _problem_text(e: Exception, store=None) -> str:
        if isinstance(e, (LedgerStoreError, LedgerWriteError)) and str(e):
            detail = str(e)
        else:
            detail = f"it could not be saved ({type(e).__name__})"
        hint = getattr(store, "hint", "Check the spend ledger")
        return f"Paid runs are paused because {detail}. {hint} before running again."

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
            self.problem = self._problem_text(e, self.store)
            if strict:
                raise LedgerUnavailable(self.problem) from None

    def _check_usable(self) -> None:
        if self.problem is not None:
            raise LedgerUnavailable(self.problem)

    def initialise(self) -> None:
        """Create the ledger file. Never replaces an existing one.

        If this process was already keeping a ledger (the file vanished while it
        ran), the file is rewritten from what is in memory. Otherwise nobody knows
        what was spent earlier today, so today is counted as fully spent and paid
        runs resume at the next UTC midnight.
        """
        if self.store is None:
            raise LedgerNotUsed("Only live mode keeps a spend ledger on disk; nothing to set up.")
        with self._lock:
            try:
                present = self.store.exists()
            except LedgerStoreError as e:
                raise LedgerWriteError(str(e)) from None
            if present:
                raise LedgerExists(LEDGER_EXISTS_HELP)
            if self.problem is not None and "another process" in self.problem:
                raise LedgerExists(self.problem)
            self.store.prepare()
            if self.problem is None and self._day:
                self._roll()  # keep what this process already counted
            else:
                self._day, self._reserved, self._runs = self._today(), 0.0, 0
                self._spent = self.daily_limit_usd
            if isinstance(self.store, KeyValueLedgerStore):
                self.store.create(self._dump())  # atomic: never replaces a record
            else:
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
        if self.assume_fallback:
            inp, out = max(inp, CONSERVATIVE_PRICE[0]), max(out, CONSERVATIVE_PRICE[1])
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
        return self.charge_usd(cost_of(usage), reservation_share)

    def charge_usd(self, cost: float, reservation_share: float) -> float:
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

    def totals(self) -> tuple[float, float]:
        """Today's (spent, reserved) in USD, unrounded. Used by the evaluation harness."""
        with self._lock:
            self._roll()
            return self._spent, self._reserved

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
                "store": (None if self.store is None else
                          "key_value" if isinstance(self.store, KeyValueLedgerStore) else "file"),
                "usable": self.problem is None,
                "problem": self.problem,
                "recovered_at_start_usd": round(self.recovered_usd, 4),
            }
