"""Deterministic measurement of inquiry-to-revenue outcomes.

This module reports only observed outcomes. Unknown stage data is excluded from
that stage's denominator and reported as a coverage gap, never treated as a
failure or success. It does not claim causal attribution.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum
from math import ceil
from statistics import median
from typing import Iterable


class ResponseOutcome(str, Enum):
    UNKNOWN = "unknown"
    RESPONDED = "responded"
    NOT_RESPONDED = "not_responded"


class QualificationOutcome(str, Enum):
    UNKNOWN = "unknown"
    QUALIFIED = "qualified"
    NOT_QUALIFIED = "not_qualified"


class AppointmentOutcome(str, Enum):
    UNKNOWN = "unknown"
    BOOKED = "booked"
    NOT_BOOKED = "not_booked"


class SaleOutcome(str, Enum):
    UNKNOWN = "unknown"
    WON = "won"
    LOST = "lost"


def _aware(value: datetime | None, field_name: str) -> None:
    if value is not None and (value.tzinfo is None or value.utcoffset() is None):
        raise ValueError(f"{field_name} must be timezone-aware")


@dataclass(frozen=True)
class InquiryOutcome:
    """One inquiry's measured journey; monetary values use one currency."""

    inquiry_id: str
    source: str
    inquiry_at: datetime
    response_outcome: ResponseOutcome = ResponseOutcome.UNKNOWN
    first_response_at: datetime | None = None
    qualification_outcome: QualificationOutcome = QualificationOutcome.UNKNOWN
    qualified_at: datetime | None = None
    appointment_outcome: AppointmentOutcome = AppointmentOutcome.UNKNOWN
    appointment_at: datetime | None = None
    sale_outcome: SaleOutcome = SaleOutcome.UNKNOWN
    won_at: datetime | None = None
    cash_collected: Decimal = Decimal("0")
    refunds: Decimal = Decimal("0")
    staff_minutes: int = 0
    currency: str = "USD"

    def __post_init__(self) -> None:
        if not self.inquiry_id.strip() or not self.source.strip():
            raise ValueError("inquiry_id and source are required")
        enum_fields = (
            ("response_outcome", self.response_outcome, ResponseOutcome),
            ("qualification_outcome", self.qualification_outcome, QualificationOutcome),
            ("appointment_outcome", self.appointment_outcome, AppointmentOutcome),
            ("sale_outcome", self.sale_outcome, SaleOutcome),
        )
        for name, value, expected_type in enum_fields:
            if not isinstance(value, expected_type):
                raise ValueError(f"{name} must be a {expected_type.__name__}")
        timestamps = {
            "inquiry_at": self.inquiry_at,
            "first_response_at": self.first_response_at,
            "qualified_at": self.qualified_at,
            "appointment_at": self.appointment_at,
            "won_at": self.won_at,
        }
        for name, value in timestamps.items():
            _aware(value, name)
        if self.response_outcome == ResponseOutcome.RESPONDED and self.first_response_at is None:
            raise ValueError("responded inquiries require first_response_at")
        if self.response_outcome != ResponseOutcome.RESPONDED and self.first_response_at is not None:
            raise ValueError("first_response_at is only valid when response_outcome is responded")
        if self.qualification_outcome == QualificationOutcome.QUALIFIED and self.qualified_at is None:
            raise ValueError("qualified inquiries require qualified_at")
        if self.qualification_outcome != QualificationOutcome.QUALIFIED and self.qualified_at is not None:
            raise ValueError("qualified_at is only valid for qualified inquiries")
        if self.appointment_outcome == AppointmentOutcome.BOOKED and self.appointment_at is None:
            raise ValueError("booked appointments require appointment_at")
        if self.appointment_outcome != AppointmentOutcome.BOOKED and self.appointment_at is not None:
            raise ValueError("appointment_at is only valid for booked appointments")
        if self.sale_outcome == SaleOutcome.WON and self.won_at is None:
            raise ValueError("won sales require won_at")
        if self.sale_outcome != SaleOutcome.WON and self.won_at is not None:
            raise ValueError("won_at is only valid for won sales")
        ordered = [value for value in timestamps.values() if value is not None]
        if any(later < earlier for earlier, later in zip(ordered, ordered[1:])):
            raise ValueError("journey timestamps must be chronological")
        if self.appointment_outcome != AppointmentOutcome.UNKNOWN and self.qualification_outcome != QualificationOutcome.QUALIFIED:
            raise ValueError("appointment outcomes require a qualified inquiry")
        if self.sale_outcome != SaleOutcome.UNKNOWN and self.qualification_outcome != QualificationOutcome.QUALIFIED:
            raise ValueError("sale outcomes require a qualified inquiry")
        if not isinstance(self.cash_collected, Decimal) or not isinstance(self.refunds, Decimal):
            raise ValueError("cash_collected and refunds must be Decimal values")
        if not self.cash_collected.is_finite() or not self.refunds.is_finite():
            raise ValueError("monetary values must be finite")
        if self.cash_collected < 0 or self.refunds < 0 or self.refunds > self.cash_collected:
            raise ValueError("monetary values must satisfy 0 <= refunds <= cash_collected")
        if isinstance(self.staff_minutes, bool) or not isinstance(self.staff_minutes, int) or self.staff_minutes < 0:
            raise ValueError("staff_minutes must be a non-negative integer")
        if len(self.currency) != 3 or not self.currency.isalpha() or self.currency.upper() != self.currency:
            raise ValueError("currency must be a three-letter uppercase code")


@dataclass(frozen=True)
class FunnelReport:
    inquiry_count: int
    response_observation_count: int
    responded_count: int
    response_rate: float | None
    median_response_seconds: float | None
    p90_response_seconds: float | None
    qualification_observation_count: int
    qualified_count: int
    qualification_rate: float | None
    appointment_observation_count: int
    booked_count: int
    appointment_rate_of_qualified: float | None
    sale_observation_count: int
    won_count: int
    close_rate_of_qualified: float | None
    gross_cash_collected: Decimal
    refunds: Decimal
    net_cash_collected: Decimal
    staff_minutes: int
    currency: str
    data_coverage: dict[str, int]


def _rate(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def _percentile(values: list[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, ceil(percentile * len(ordered)) - 1)]


def build_funnel_report(inquiries: Iterable[InquiryOutcome]) -> FunnelReport:
    """Aggregate one inquiry cohort without imputing unknown outcomes."""
    records = list(inquiries)
    ids = [record.inquiry_id for record in records]
    if len(ids) != len(set(ids)):
        raise ValueError("inquiry_id values must be unique within a report")
    currencies = {record.currency for record in records}
    if len(currencies) > 1:
        raise ValueError("all inquiries in a report must use the same currency")
    currency = next(iter(currencies), "USD")

    response_observed = [r for r in records if r.response_outcome != ResponseOutcome.UNKNOWN]
    responded = [r for r in response_observed if r.response_outcome == ResponseOutcome.RESPONDED]
    latencies = [(r.first_response_at - r.inquiry_at).total_seconds() for r in responded]

    qualification_observed = [r for r in records if r.qualification_outcome != QualificationOutcome.UNKNOWN]
    qualified = [r for r in qualification_observed if r.qualification_outcome == QualificationOutcome.QUALIFIED]
    appointment_observed = [r for r in qualified if r.appointment_outcome != AppointmentOutcome.UNKNOWN]
    booked = [r for r in appointment_observed if r.appointment_outcome == AppointmentOutcome.BOOKED]
    sale_observed = [r for r in qualified if r.sale_outcome != SaleOutcome.UNKNOWN]
    won = [r for r in sale_observed if r.sale_outcome == SaleOutcome.WON]

    gross = sum((r.cash_collected for r in records), Decimal("0"))
    refunds = sum((r.refunds for r in records), Decimal("0"))
    return FunnelReport(
        inquiry_count=len(records),
        response_observation_count=len(response_observed),
        responded_count=len(responded),
        response_rate=_rate(len(responded), len(response_observed)),
        median_response_seconds=median(latencies) if latencies else None,
        p90_response_seconds=_percentile(latencies, 0.90),
        qualification_observation_count=len(qualification_observed),
        qualified_count=len(qualified),
        qualification_rate=_rate(len(qualified), len(qualification_observed)),
        appointment_observation_count=len(appointment_observed),
        booked_count=len(booked),
        appointment_rate_of_qualified=_rate(len(booked), len(appointment_observed)),
        sale_observation_count=len(sale_observed),
        won_count=len(won),
        close_rate_of_qualified=_rate(len(won), len(sale_observed)),
        gross_cash_collected=gross,
        refunds=refunds,
        net_cash_collected=gross - refunds,
        staff_minutes=sum(r.staff_minutes for r in records),
        currency=currency,
        data_coverage={
            "response_unknown": len(records) - len(response_observed),
            "qualification_unknown": len(records) - len(qualification_observed),
            "appointment_unknown_among_qualified": len(qualified) - len(appointment_observed),
            "sale_unknown_among_qualified": len(qualified) - len(sale_observed),
        },
    )
