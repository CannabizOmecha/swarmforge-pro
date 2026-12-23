"""Evidence-backed opportunity scoring and unit-economics calculations.

This module is deterministic. It does not use an LLM, infer missing evidence,
or claim that a weighted score proves market demand. Scores prioritize research;
paid validation and observed customer behavior determine commercial decisions.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from enum import Enum
from math import isfinite
from typing import Mapping

class Factor(str, Enum):
    PROBLEM_SEVERITY = "problem_severity"
    FINANCIAL_VALUE = "financial_value"
    FREQUENCY = "frequency"
    WILLINGNESS_TO_PAY = "willingness_to_pay"
    TIME_TO_VALUE = "time_to_value"
    MARKET_ACCESS = "market_access"
    REPEATABILITY = "repeatability"
    DEFENSIBILITY = "defensibility"

DEFAULT_WEIGHTS: dict[Factor, float] = {
    Factor.PROBLEM_SEVERITY: 0.20,
    Factor.FINANCIAL_VALUE: 0.20,
    Factor.FREQUENCY: 0.15,
    Factor.WILLINGNESS_TO_PAY: 0.15,
    Factor.TIME_TO_VALUE: 0.10,
    Factor.MARKET_ACCESS: 0.10,
    Factor.REPEATABILITY: 0.05,
    Factor.DEFENSIBILITY: 0.05,
}

@dataclass(frozen=True)
class FactorAssessment:
    """A 0-5 assessment with traceable evidence; 0 is a supported low score."""
    score: int
    evidence_refs: tuple[str, ...]
    confidence: float = 0.5
    rationale: str = ""

    def __post_init__(self) -> None:
        if isinstance(self.score, bool) or not isinstance(self.score, int) or not 0 <= self.score <= 5:
            raise ValueError("factor score must be an integer from 0 through 5")
        refs = tuple(ref.strip() for ref in self.evidence_refs if isinstance(ref, str) and ref.strip())
        if not refs:
            raise ValueError("each scored factor requires at least one evidence reference")
        object.__setattr__(self, "evidence_refs", refs)
        if not isfinite(self.confidence) or not 0.0 <= self.confidence <= 1.0:
            raise ValueError("confidence must be finite and between 0 and 1")
        if len(self.rationale) > 1000:
            raise ValueError("rationale must be 1000 characters or fewer")

@dataclass(frozen=True)
class UnitEconomics:
    """Per-qualified-prospect economics in one consistent currency and period.

    Revenue, delivery cost, CAC and expected risk cost are per won customer.
    Qualified-prospect cost is incurred whether or not the prospect converts.
    """
    close_probability: float
    revenue_per_customer: float
    delivery_cost_per_customer: float
    acquisition_cost_per_customer: float
    expected_risk_cost_per_customer: float = 0.0
    cost_per_qualified_prospect: float = 0.0

    def __post_init__(self) -> None:
        if not isfinite(self.close_probability) or not 0.0 <= self.close_probability <= 1.0:
            raise ValueError("close_probability must be between 0 and 1")
        for name in ("revenue_per_customer", "delivery_cost_per_customer", "acquisition_cost_per_customer", "expected_risk_cost_per_customer", "cost_per_qualified_prospect"):
            value = getattr(self, name)
            if not isfinite(value) or value < 0:
                raise ValueError(f"{name} must be finite and non-negative")

    @property
    def contribution_per_customer(self) -> float:
        return self.revenue_per_customer - self.delivery_cost_per_customer - self.acquisition_cost_per_customer - self.expected_risk_cost_per_customer

    @property
    def expected_value_per_qualified_prospect(self) -> float:
        return self.close_probability * self.contribution_per_customer - self.cost_per_qualified_prospect

    @property
    def contribution_margin(self) -> float | None:
        if self.revenue_per_customer == 0:
            return None
        return self.contribution_per_customer / self.revenue_per_customer

@dataclass(frozen=True)
class Opportunity:
    name: str
    customer_segment: str
    problem_statement: str
    buyer_role: str
    assessments: Mapping[Factor, FactorAssessment] = field(default_factory=dict)
    economics: UnitEconomics | None = None

    def __post_init__(self) -> None:
        for name in ("name", "customer_segment", "problem_statement", "buyer_role"):
            if not getattr(self, name).strip():
                raise ValueError(f"{name} is required")
        unknown = set(self.assessments) - set(Factor)
        if unknown:
            raise ValueError(f"unknown assessment factors: {sorted(map(str, unknown))}")

@dataclass(frozen=True)
class OpportunityScore:
    opportunity_name: str
    score_0_to_100: float | None
    evidence_confidence_0_to_1: float | None
    missing_factors: tuple[str, ...]
    expected_value_per_qualified_prospect: float | None
    contribution_per_customer: float | None
    contribution_margin: float | None
    decision_status: str

def score_opportunity(opportunity: Opportunity, weights: Mapping[Factor, float] | None = None) -> OpportunityScore:
    """Score without filling gaps or conflating attractiveness with proof.

    Default weights are initial prioritization hypotheses, not universal constants.
    Weights must include every factor, be non-negative and sum to one.
    """
    selected = dict(DEFAULT_WEIGHTS if weights is None else weights)
    if set(selected) != set(Factor):
        raise ValueError("weights must contain every Factor exactly once")
    if any(not isfinite(value) or value < 0 for value in selected.values()):
        raise ValueError("weights must be finite and non-negative")
    if abs(sum(selected.values()) - 1.0) > 1e-9:
        raise ValueError("weights must sum to 1.0")
    missing = tuple(f.value for f in Factor if f not in opportunity.assessments)
    score = confidence = None
    if not missing:
        score = sum((opportunity.assessments[f].score / 5.0) * selected[f] * 100.0 for f in Factor)
        confidence = sum(opportunity.assessments[f].confidence * selected[f] for f in Factor)
    economics = opportunity.economics
    expected = economics.expected_value_per_qualified_prospect if economics else None
    contribution = economics.contribution_per_customer if economics else None
    margin = economics.contribution_margin if economics else None
    if missing:
        status = "insufficient_evidence"
    elif economics is None:
        status = "research_scored_economics_unknown"
    elif expected is None or expected <= 0 or contribution is None or contribution <= 0:
        status = "do_not_scale_negative_or_unproven_unit_economics"
    else:
        status = "candidate_for_paid_validation_not_proven"
    return OpportunityScore(
        opportunity_name=opportunity.name,
        score_0_to_100=round(score, 2) if score is not None else None,
        evidence_confidence_0_to_1=round(confidence, 3) if confidence is not None else None,
        missing_factors=missing,
        expected_value_per_qualified_prospect=round(expected, 2) if expected is not None else None,
        contribution_per_customer=round(contribution, 2) if contribution is not None else None,
        contribution_margin=round(margin, 4) if margin is not None else None,
        decision_status=status,
    )
