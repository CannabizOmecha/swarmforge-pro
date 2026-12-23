from __future__ import annotations
import pytest
from swarmforge.business.opportunity import DEFAULT_WEIGHTS, Factor, FactorAssessment, Opportunity, UnitEconomics, score_opportunity

def full_assessments(score: int = 4):
    return {factor: FactorAssessment(score, (f"evidence://{factor.value}",), 0.8) for factor in Factor}

def sample_opportunity(**kwargs):
    return Opportunity(name="Missed-inquiry follow-up", customer_segment="small local service businesses", problem_statement="Qualified inquiries are not followed up consistently.", buyer_role="owner/operator", **kwargs)

def test_default_weights_are_complete_and_sum_to_one():
    assert set(DEFAULT_WEIGHTS) == set(Factor)
    assert sum(DEFAULT_WEIGHTS.values()) == pytest.approx(1.0)

def test_missing_evidence_is_not_silently_scored_as_zero():
    result = score_opportunity(sample_opportunity(assessments={}))
    assert result.score_0_to_100 is None
    assert result.decision_status == "insufficient_evidence"
    assert len(result.missing_factors) == len(Factor)

def test_full_evidence_scores_deterministically_and_separates_confidence():
    result = score_opportunity(sample_opportunity(assessments=full_assessments(4)))
    assert result.score_0_to_100 == 80.0
    assert result.evidence_confidence_0_to_1 == 0.8
    assert result.decision_status == "research_scored_economics_unknown"

def test_assessment_requires_traceable_evidence():
    with pytest.raises(ValueError, match="evidence reference"):
        FactorAssessment(3, ())

@pytest.mark.parametrize("score", [-1, 6, 2.5, True])
def test_factor_score_range_and_type_are_enforced(score):
    with pytest.raises(ValueError):
        FactorAssessment(score, ("interview:001",))

def test_unit_economics_calculates_expected_value_per_qualified_prospect():
    economics = UnitEconomics(0.25, 1200, 300, 100, 50, 25)
    assert economics.contribution_per_customer == 750
    assert economics.expected_value_per_qualified_prospect == pytest.approx(162.5)
    assert economics.contribution_margin == pytest.approx(0.625)

def test_negative_expected_economics_blocks_scaling_status():
    economics = UnitEconomics(0.1, 100, 80, 30, 0, 5)
    result = score_opportunity(sample_opportunity(assessments=full_assessments(), economics=economics))
    assert result.expected_value_per_qualified_prospect < 0
    assert result.decision_status == "do_not_scale_negative_or_unproven_unit_economics"

def test_positive_economics_only_qualifies_for_validation_not_proven_success():
    economics = UnitEconomics(0.5, 1000, 250, 100, 0, 20)
    result = score_opportunity(sample_opportunity(assessments=full_assessments(), economics=economics))
    assert result.expected_value_per_qualified_prospect == 305
    assert result.decision_status == "candidate_for_paid_validation_not_proven"

def test_invalid_weight_sets_are_rejected():
    bad = dict(DEFAULT_WEIGHTS)
    bad[Factor.PROBLEM_SEVERITY] = 0.5
    with pytest.raises(ValueError, match="sum to 1.0"):
        score_opportunity(sample_opportunity(assessments=full_assessments()), bad)

def test_zero_revenue_has_no_defined_contribution_margin():
    economics = UnitEconomics(0, 0, 0, 0)
    assert economics.contribution_margin is None

def test_invalid_economics_are_rejected():
    with pytest.raises(ValueError, match="close_probability"):
        UnitEconomics(1.2, 10, 1, 1)
