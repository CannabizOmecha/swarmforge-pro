"""Typed configuration loaded from environment variables.

Every setting is validated at startup. A bad value stops the app from
booting (fail closed) instead of running with a surprising default.
Secrets live only in the environment, never in the code.
"""

from __future__ import annotations

import os
from urllib.parse import urlsplit
from typing import Literal, Mapping

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, field_validator

PREFIX = "SWARMFORGE_"


class ConfigError(RuntimeError):
    """Raised when the environment holds an invalid setting."""


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    environment: Literal["development", "test", "production"] = "production"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    # Write actions (POST endpoints) need this key in the X-API-Key header.
    # If it is not set, write actions are disabled rather than left open.
    api_key: SecretStr | None = None

    # Requests per minute allowed for one client.
    rate_limit_per_minute: int = Field(default=60, ge=1, le=10_000)
    # Optional ceiling for the whole instance. 0 (default) means off: a shared
    # bucket lets one attacker with many addresses lock everyone out.
    global_rate_limit_per_minute: int = Field(default=0, ge=0, le=100_000)

    # Number of trusted reverse-proxy hops allowed to supply X-Forwarded-For.
    # Zero ignores forwarded headers entirely; configure only for a known proxy.
    trusted_proxy_hops: int = Field(default=0, ge=0, le=5)

    # Largest request body accepted, in bytes.
    max_body_bytes: int = Field(default=65_536, ge=1_024, le=10_485_760)

    # Origins allowed to call the API from a browser. Empty means same-origin only.
    allowed_origins: tuple[str, ...] = ()

    # Interactive /docs page. Unset means on everywhere except production.
    enable_docs: bool | None = None

    # ---- expert swarm engine (off unless chosen) --------------------------
    # off: no runs. demo: offline test model, no cost, output labelled demo.
    # live: real Claude calls; also needs ANTHROPIC_API_KEY in the environment.
    engine: Literal["off", "demo", "live"] = "off"
    model: str = Field(default="claude-opus-5-5", pattern=r"^claude-[a-z0-9-]{1,60}$")
    effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    # Token ceiling for each model call (thinking included).
    max_tokens_per_call: int = Field(default=16_000, ge=2_048, le=64_000)
    # Hard daily ceiling, in US dollars, on estimated model spend (UTC day).
    daily_spend_limit_usd: float = Field(default=5.0, ge=0.0, le=1_000.0)
    # Re-run a declined call on another model inside the same request. Off by
    # default: any call may then be served at an unknown (dearer) price, so the
    # cap reserves every call at the most expensive rate, about $11 per run.
    refusal_fallback: bool = False
    audit_path: str = Field(default="audit/log.jsonl", min_length=1, max_length=255)
    # Where live mode keeps today's spend so a restart does not reset the cap.
    # Point it at a persistent disk where the host has one.
    spend_ledger_path: str = Field(default="state/spend-ledger.json", min_length=1, max_length=255)
    # Optional Redis-compatible store for the ledger (e.g. Render Key Value's internal
    # URL). When set it replaces the file, so web-service restarts don't wipe it.
    spend_ledger_url: SecretStr | None = None
    max_stored_runs: int = Field(default=100, ge=1, le=1_000)

    @field_validator("spend_ledger_url")
    @classmethod
    def _ledger_url(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None or value.get_secret_value() == "":
            return None
        if not value.get_secret_value().startswith(("redis://", "rediss://")):
            raise ValueError("must start with redis:// or rediss://")
        return value

    @field_validator("api_key")
    @classmethod
    def _key_strength(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        raw = value.get_secret_value()
        if raw == "":
            return None
        if len(raw) < 32:
            raise ValueError("must be at least 32 characters")
        return value

    @field_validator("allowed_origins")
    @classmethod
    def _origins(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for origin in value:
            if origin == "*":
                raise ValueError("'*' is not allowed; list each origin")
            try:
                parsed = urlsplit(origin)
                hostname = (parsed.hostname or "").lower()
                _ = parsed.port  # force validation of malformed/out-of-range ports
            except ValueError:
                raise ValueError(f"origin {origin!r} is malformed") from None
            local_http = parsed.scheme == "http" and hostname in {"localhost", "127.0.0.1", "::1"}
            secure_https = parsed.scheme == "https" and bool(hostname)
            if not (local_http or secure_https):
                raise ValueError(f"origin {origin!r} must use https (or exact localhost)")
            if parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment:
                raise ValueError(f"origin {origin!r} must contain only scheme, host and optional port")
        return value

    @property
    def writes_enabled(self) -> bool:
        return self.api_key is not None

    @property
    def docs_enabled(self) -> bool:
        if self.enable_docs is None:
            return self.environment != "production"
        return self.enable_docs


_BOOL = {"1": True, "true": True, "yes": True, "on": True,
         "0": False, "false": False, "no": False, "off": False}


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Build Settings from SWARMFORGE_* variables. Raises ConfigError on bad input."""
    source = os.environ if env is None else env
    raw: dict[str, object] = {}
    for name in Settings.model_fields:
        key = PREFIX + name.upper()
        if key not in source:
            continue
        value = source[key].strip()
        if name == "allowed_origins":
            raw[name] = tuple(o.strip() for o in value.split(",") if o.strip())
        elif name in ("enable_docs", "refusal_fallback"):
            if value.lower() not in _BOOL:
                raise ConfigError(f"{key} must be true or false")
            raw[name] = _BOOL[value.lower()]
        elif name == "log_level":
            raw[name] = value.upper()
        elif name in ("engine", "effort", "model"):
            raw[name] = value.lower()
        else:
            raw[name] = value
    try:
        return Settings(**raw)
    except ValidationError as exc:
        problems = "; ".join(
            f"{PREFIX}{str(err['loc'][0]).upper()}: {err['msg']}" for err in exc.errors()
        )
        raise ConfigError(problems) from None


def unknown_settings(env: Mapping[str, str] | None = None) -> list[str]:
    """Names of SWARMFORGE_* variables this version does not use (likely typos)."""
    source = os.environ if env is None else env
    return sorted(k for k in source if k.startswith(PREFIX)
                  and k[len(PREFIX):].lower() not in Settings.model_fields)
