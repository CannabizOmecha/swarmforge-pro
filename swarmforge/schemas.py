"""Typed contracts every agent must satisfy. Anything that fails validation is rejected, not guessed at.

Ported from PR #8; adds the `demo` flag on results.
"""
from __future__ import annotations

from enum import Enum
from typing import Literal

from typing import Annotated

from pydantic import BaseModel, Field

# Bounded text keeps every prompt near the input size the spend cap reserves.
Line = Annotated[str, Field(max_length=500)]


class Proposal(BaseModel):
    title: str = Field(max_length=200)
    rationale: str = Field(max_length=2_000)
    first_principles: list[Line] = Field(max_length=10, description="Irreducible facts/constraints the proposal rests on")
    steps: list[Line] = Field(max_length=12)
    risks: list[Line] = Field(max_length=10)
    reversible: bool = Field(description="False if any step cannot be cheaply undone")
    confidence: float = Field(ge=0.0, le=1.0)


class Critique(BaseModel):
    fatal_flaws: list[Line] = Field(max_length=10)
    weaknesses: list[Line] = Field(max_length=10)
    hidden_assumptions: list[Line] = Field(max_length=10)
    score: int = Field(ge=0, le=10, description="0 = unusable, 10 = robust")


class Verdict(BaseModel):
    chosen_index: int = Field(ge=0)
    why: str = Field(max_length=2_000)
    next_step: str = Field(max_length=1_000, description="One concrete, verifiable action")
    success_metric: str = Field(max_length=1_000)
    dissent: str = Field(max_length=2_000, description="Strongest argument against the choice")


class RunStatus(str, Enum):
    running = "running"
    completed = "completed"            # recommendation ready, reversible
    awaiting_approval = "awaiting_approval"  # irreversible -> human must sign off
    approved = "approved"
    rejected = "rejected"
    failed = "failed"


class Expert(BaseModel):
    name: str
    lens: str


class ProposalRecord(BaseModel):
    expert: str
    proposal: Proposal | None = None
    critique: Critique | None = None
    error: str | None = None


class RunResult(BaseModel):
    id: str
    goal: str
    status: RunStatus
    proposals: list[ProposalRecord]
    verdict: Verdict | None = None
    chosen: Proposal | None = None
    error: str | None = None
    decided_by: Literal["swarm", "human"] = "swarm"
    demo: bool = Field(default=False, description="True when produced by the offline demo model")
    approval_reason: str | None = Field(default=None, description="Why the run waits for a person, if it does")
