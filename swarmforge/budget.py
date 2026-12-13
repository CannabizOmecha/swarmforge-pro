"""Daily spend cap for paid model calls.

How the cap works:
- Before a run starts, the worst-case cost of the whole run (every call using
  its full token allowance) is reserved. The run is refused if that reservation
  does not fit in what is left of today's limit (UTC day).
- After each call, the actual token usage is charged and the reservation shrinks.
- Only one run is in flight at a time, so actual spend can exceed the limit by
  at most one call's server-side fallback re-run.

The ledger lives in memory: a restart (Render's free plan sleeps when idle)
resets it. Set a spend limit in the Anthropic Console as the hard backstop.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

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
            self._roll()
            if self._spent + self._reserved + amount > self.daily_limit_usd + 1e-9:
                raise BudgetExceeded(
                    f"A run can cost up to ${amount:.2f}; ${self.remaining_locked():.2f} of today's "
                    f"${self.daily_limit_usd:.2f} limit is left."
                )
            self._reserved += amount
            self._runs += 1
            return amount

    def charge(self, usage: Usage, reservation_share: float) -> float:
        cost = cost_of(usage)
        with self._lock:
            self._roll()
            self._spent += cost
            self._reserved = max(0.0, self._reserved - reservation_share)
        return cost

    def release(self, amount: float) -> None:
        with self._lock:
            self._reserved = max(0.0, self._reserved - amount)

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
            }
