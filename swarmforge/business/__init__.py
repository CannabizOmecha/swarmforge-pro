"""Deterministic business decision support for SwarmForge."""
from .opportunity import (
    DEFAULT_WEIGHTS, Factor, FactorAssessment, Opportunity, OpportunityScore,
    UnitEconomics, score_opportunity,
)
from .outcomes import (
    AppointmentOutcome, FunnelReport, InquiryOutcome, QualificationOutcome,
    ResponseOutcome, SaleOutcome, build_funnel_report,
)

__all__ = [
    "DEFAULT_WEIGHTS", "Factor", "FactorAssessment", "Opportunity",
    "OpportunityScore", "UnitEconomics", "score_opportunity",
    "AppointmentOutcome", "FunnelReport", "InquiryOutcome",
    "QualificationOutcome", "ResponseOutcome", "SaleOutcome",
    "build_funnel_report",
]
