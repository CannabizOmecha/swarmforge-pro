"""LLM backends. Every call returns a schema-validated pydantic object and its cost, or raises LLMError.

Ported from PR #8. Changes: the SDK is imported lazily so the service boots
without it, every call reports token usage for the spend cap, the per-call
token ceiling and effort come from settings, and refusals are reported with
their category.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Protocol, TypeVar

from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)

FALLBACK_BETA = "server-side-fallback-2026-07-01"


class LLMError(RuntimeError):
    pass


@dataclass(frozen=True)
class Usage:
    """Tokens one call consumed. `fallback` is True when another model served the call."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    model: str = ""
    fallback: bool = False


class LLM(Protocol):
    def structured(self, system: str, prompt: str, schema: type[T]) -> tuple[T, Usage]: ...


def strict_schema(schema: type[BaseModel]) -> dict:
    """Structured outputs require additionalProperties: false on every object."""
    s = schema.model_json_schema()

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                node["additionalProperties"] = False
                node.setdefault("required", list(node.get("properties", {})))
            for k in ("minimum", "maximum", "maxLength", "maxItems"):  # keep the API schema simple;
                node.pop(k, None)                           # pydantic re-validates below
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(s)
    return s


def _usage_from(resp) -> Usage:
    u = getattr(resp, "usage", None)
    fallback = any(getattr(it, "type", None) == "fallback_message"
                   for it in (getattr(u, "iterations", None) or []))
    return Usage(
        input_tokens=int(getattr(u, "input_tokens", 0) or 0),
        output_tokens=int(getattr(u, "output_tokens", 0) or 0),
        cache_read_tokens=int(getattr(u, "cache_read_input_tokens", 0) or 0),
        cache_write_tokens=int(getattr(u, "cache_creation_input_tokens", 0) or 0),
        model=str(getattr(resp, "model", "") or ""),
        fallback=fallback,
    )


class ClaudeLLM:
    """Claude via the Anthropic SDK: JSON-schema output, adaptive thinking, optional refusal fallback."""

    def __init__(self, model: str, effort: str, max_tokens: int, refusal_fallback: bool = True,
                 client=None, timeout_seconds: float = 300.0):
        import anthropic  # lazy: the service runs without the SDK when the engine is off

        self._anthropic = anthropic
        self.client = client or anthropic.Anthropic(max_retries=0, timeout=timeout_seconds)
        self.model, self.effort, self.max_tokens = model, effort, max_tokens
        self.refusal_fallback = refusal_fallback

    def structured(self, system: str, prompt: str, schema: type[T]) -> tuple[T, Usage]:
        a = self._anthropic
        kwargs = dict(
            model=self.model,
            max_tokens=self.max_tokens,
            system=system,
            messages=[{"role": "user", "content": prompt}],
            thinking={"type": "adaptive"},
            output_config={
                "effort": self.effort,
                "format": {"type": "json_schema", "schema": strict_schema(schema)},
            },
        )
        if self.refusal_fallback:
            kwargs.update(betas=[FALLBACK_BETA], fallbacks="default")
        try:
            resp = self.client.beta.messages.create(**kwargs)
        except a.RateLimitError as e:
            raise LLMError("rate limited by the model provider") from e
        except a.APIStatusError as e:
            if e.status_code >= 500:
                # The request may have been processed before the error: assume it was billed.
                raise PossiblyBilledError(f"model provider returned HTTP {e.status_code}") from e
            raise LLMError(f"model provider returned HTTP {e.status_code}") from e
        except a.APIConnectionError as e:  # includes timeouts: the server may still finish and bill
            raise PossiblyBilledError("could not reach the model provider") from e
        except a.APIError as e:  # e.g. a response the SDK could not validate
            raise PossiblyBilledError(f"unexpected model provider response ({type(e).__name__})") from e

        usage = _usage_from(resp)
        if resp.stop_reason == "refusal":
            details = getattr(resp, "stop_details", None)
            cat = getattr(details, "category", None) if details else None
            raise UsageError(f"model declined (category={cat})", usage)
        if resp.stop_reason == "max_tokens":
            raise UsageError("output truncated at the per-call token limit", usage)
        text = next((b.text for b in resp.content if getattr(b, "type", None) == "text"), None)
        if text is None:
            raise UsageError("no text block in response", usage)
        try:
            return schema.model_validate(json.loads(text)), usage
        except (json.JSONDecodeError, ValidationError) as e:
            raise UsageError(f"schema validation failed: {e.__class__.__name__}", usage) from e


class UsageError(LLMError):
    """An LLM failure that still consumed tokens, so the spend cap can charge for it."""

    def __init__(self, message: str, usage: Usage):
        super().__init__(message)
        self.usage = usage


class PossiblyBilledError(LLMError):
    """A failure after which nobody knows whether tokens were billed (timeouts,
    dropped connections, 5xx). The spend cap charges the call's full reservation."""


def _expert_name(system: str) -> str:
    marker = "You are the "
    if marker in system:
        return system.split(marker, 1)[1].split(" expert", 1)[0][:40]
    return "unknown"


class FakeLLM:
    """Deterministic offline backend for tests and demo mode. Spends nothing; output is labelled demo."""

    def __init__(self, irreversible: bool = False, fail_experts: set[str] | None = None,
                 judge_index: int | None = 0, output_tokens: int = 0):
        self.irreversible = irreversible
        self.fail_experts = fail_experts or set()
        self.judge_index = judge_index
        self.output_tokens = output_tokens
        self.calls: list[tuple[str, str]] = []

    def structured(self, system: str, prompt: str, schema: type[T]) -> tuple[T, Usage]:
        from .schemas import Critique, Proposal, Verdict

        self.calls.append((schema.__name__, system[:60]))
        usage = Usage(output_tokens=self.output_tokens, model="demo")
        for name in self.fail_experts:
            if f"the {name} expert" in system:
                raise UsageError(f"simulated failure for {name}", usage)
        if schema is Proposal:
            return Proposal(
                title=f"[demo] plan from the {_expert_name(system)} expert",
                rationale="Demo proposal from the offline test model, not a real analysis.",
                first_principles=["Value is delivered only when a real user benefits"],
                steps=["Define one measurable outcome", "Ship the smallest test", "Measure"],
                risks=["Demo output is not real"],
                reversible=not self.irreversible,
                confidence=0.5,
            ), usage
        if schema is Critique:
            return Critique(fatal_flaws=[], weaknesses=["Untested"], hidden_assumptions=["Demand exists"],
                            score=5), usage
        if schema is Verdict:
            return Verdict(
                chosen_index=self.judge_index if self.judge_index is not None else 0,
                why="[demo] Highest critic score.", next_step="Write the outcome as one sentence.",
                success_metric="One user confirms value", dissent="Sample size of one.",
            ), usage
        raise LLMError(f"FakeLLM has no stub for {schema.__name__}")
