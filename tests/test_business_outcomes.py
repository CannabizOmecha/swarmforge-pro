from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from swarmforge.business.outcomes import (
    AppointmentOutcome,
    InquiryOutcome,
    QualificationOutcome,
    ResponseOutcome,
    SaleOutcome,
    build_funnel_report,
)

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)


def record(inquiry_id="a", **kwargs):
    kwargs.setdefault("inquiry_at", T0)
    return InquiryOutcome(inquiry_id=inquiry_id, source="website", **kwargs)


def test_unknown_stages_are_excluded_from_denominators_and_reported():
    report = build_funnel_report([
        record("a", response_outcome=ResponseOutcome.RESPONDED,
               first_response_at=T0 + timedelta(seconds=30)),
        record("b", response_outcome=ResponseOutcome.NOT_RESPONDED,
               qualification_outcome=QualificationOutcome.NOT_QUALIFIED),
        record("c"),
    ])
    assert report.response_observation_count == 2
    assert report.response_rate == 0.5
    assert report.qualification_rate == 0.0
    assert report.data_coverage["response_unknown"] == 1
    assert report.data_coverage["qualification_unknown"] == 2


def test_funnel_rates_response_latency_and_cash_are_deterministic():
    report = build_funnel_report([
        record("a", response_outcome=ResponseOutcome.RESPONDED,
               first_response_at=T0 + timedelta(seconds=10),
               qualification_outcome=QualificationOutcome.QUALIFIED,
               qualified_at=T0 + timedelta(minutes=1),
               appointment_outcome=AppointmentOutcome.BOOKED,
               appointment_at=T0 + timedelta(minutes=2),
               sale_outcome=SaleOutcome.WON, won_at=T0 + timedelta(hours=1),
               cash_collected=Decimal("1200.00"), refunds=Decimal("100.00"),
               staff_minutes=20),
        record("b", response_outcome=ResponseOutcome.RESPONDED,
               first_response_at=T0 + timedelta(seconds=50),
               qualification_outcome=QualificationOutcome.QUALIFIED,
               qualified_at=T0 + timedelta(minutes=2),
               appointment_outcome=AppointmentOutcome.NOT_BOOKED,
               sale_outcome=SaleOutcome.LOST, staff_minutes=10),
    ])
    assert report.response_rate == 1.0
    assert report.median_response_seconds == 30
    assert report.p90_response_seconds == 50
    assert report.qualification_rate == 1.0
    assert report.appointment_rate_of_qualified == 0.5
    assert report.close_rate_of_qualified == 0.5
    assert report.net_cash_collected == Decimal("1100.00")
    assert report.staff_minutes == 30


def test_duplicate_inquiry_ids_are_rejected():
    with pytest.raises(ValueError, match="unique"):
        build_funnel_report([record("same"), record("same")])


def test_mixed_currencies_are_rejected():
    with pytest.raises(ValueError, match="same currency"):
        build_funnel_report([record("a"), record("b", currency="CAD")])


def test_timezone_naive_timestamps_are_rejected():
    with pytest.raises(ValueError, match="timezone-aware"):
        record(inquiry_at=datetime(2026, 12, 1, 9, 0))


def test_invalid_stage_transition_is_rejected():
    with pytest.raises(ValueError, match="sale outcomes require a qualified inquiry"):
        record(sale_outcome=SaleOutcome.WON, won_at=T0 + timedelta(hours=1))


def test_response_timestamp_requires_responded_outcome():
    with pytest.raises(ValueError, match="only valid when response_outcome is responded"):
        record(first_response_at=T0 + timedelta(seconds=1))


def test_unknown_observations_do_not_become_zero_rates():
    report = build_funnel_report([record()])
    assert report.response_rate is None
    assert report.qualification_rate is None
    assert report.close_rate_of_qualified is None
    assert report.net_cash_collected == Decimal("0")


def test_string_values_cannot_bypass_explicit_outcome_enum():
    with pytest.raises(ValueError, match="must be a ResponseOutcome"):
        record(response_outcome="responded", first_response_at=T0 + timedelta(seconds=1))


def test_appointment_outcomes_require_qualification():
    with pytest.raises(ValueError, match="appointment outcomes require a qualified inquiry"):
        record(appointment_outcome=AppointmentOutcome.NOT_BOOKED)
