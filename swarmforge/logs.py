"""Structured JSON logging. One line per event, easy to search in Render logs."""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone

_RESERVED = set(vars(logging.LogRecord("", 0, "", 0, "", None, None)).keys()) | {"message"}
_SAFE_EXTRA_FIELDS = {"request_id", "method", "path", "status", "duration_ms", "setting",
                      "client_bucket", "peer_bucket", "forwarded_hops"}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "ts": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        # Allowlist structured fields: arbitrary extras can accidentally carry
        # credentials, request bodies, customer data, or provider responses.
        for key in _SAFE_EXTRA_FIELDS:
            if hasattr(record, key):
                value = getattr(record, key)
                if isinstance(value, (str, int, float, bool)) or value is None:
                    payload[key] = value
        if record.exc_info and record.exc_info[0]:
            payload["exception_type"] = record.exc_info[0].__name__
        return json.dumps(payload, default=str)


def configure_logging(level: str) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger("swarmforge")
    root.handlers[:] = [handler]
    root.setLevel(level)
    root.propagate = False
