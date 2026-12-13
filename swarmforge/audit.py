"""Append-only, hash-chained audit log: every run and every human decision is tamper-evident.

Ported from PR #8. Changes: the last hash is cached instead of re-reading the
whole file on every append, and verify() reports a corrupt line as a broken
chain instead of raising.
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from pathlib import Path

GENESIS = "0" * 64


def _digest(body: dict) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


class AuditLog:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._last: str | None = None

    def _read_last_hash(self) -> str:
        if not self.path.exists():
            return GENESIS
        last = None
        with self.path.open() as f:
            for line in f:
                if line.strip():
                    last = line
        if last is None:
            return GENESIS
        try:
            return json.loads(last)["hash"]
        except (json.JSONDecodeError, KeyError, TypeError):
            # A corrupt tail must not stop new records; the break stays visible to verify().
            return GENESIS

    def append(self, event: str, data: dict) -> str:
        with self._lock:
            if self._last is None:
                self._last = self._read_last_hash()
            body = {"ts": time.time(), "event": event, "data": data, "prev": self._last}
            body["hash"] = _digest(body)
            with self.path.open("a") as f:
                f.write(json.dumps(body, sort_keys=True) + "\n")
            self._last = body["hash"]
            return body["hash"]

    def verify(self) -> bool:
        """True when every record links to the one before it and none was altered."""
        if not self.path.exists():
            return True
        prev = GENESIS
        try:
            with self.path.open() as f:
                for line in f:
                    if not line.strip():
                        continue
                    rec = json.loads(line)
                    h = rec.pop("hash")
                    if rec.get("prev") != prev or _digest(rec) != h:
                        return False
                    prev = h
        except (json.JSONDecodeError, KeyError, TypeError, AttributeError):
            return False
        return True
