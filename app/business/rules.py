"""Deterministic business rules. Pure functions: no database, no LLM, no clock.
Everything they need is passed in, so the same input always gives the same output."""

from dataclasses import dataclass
from datetime import datetime

from app.business.policy_config import PolicyConfig


@dataclass(frozen=True)
class Eligibility:
    eligible: bool
    reason_code: str  # OK | AIRLINE_CANCELLED | ALREADY_CANCELLED | FLIGHT_DEPARTED | TOO_CLOSE_TO_DEPARTURE
    message: str


@dataclass(frozen=True)
class RefundQuote:
    price_paid_inr: int
    refund_percent: int
    gross_refund_inr: int  # price * percent, before the fee
    fee_inr: int
    refund_inr: int  # what the customer gets back (never negative)
    rule_applied: str  # airline_cancelled | grace_period | tier_<N>h


def hours_between(later: datetime, earlier: datetime) -> float:
    return (later - earlier).total_seconds() / 3600


def check_cancellation_eligibility(
    *,
    booking_status: str,
    flight_status: str,
    departs_at: datetime,
    now: datetime,
    config: PolicyConfig,
) -> Eligibility:
    if booking_status == "cancelled":
        return Eligibility(False, "ALREADY_CANCELLED", "This booking is already cancelled.")

    # Assumption: an airline-cancelled flight is always cancellable, whatever the time.
    if flight_status == "cancelled":
        return Eligibility(
            True,
            "AIRLINE_CANCELLED",
            "The airline cancelled this flight, so the booking can be cancelled for a full refund.",
        )

    hours_before = hours_between(departs_at, now)
    if hours_before <= 0:
        return Eligibility(False, "FLIGHT_DEPARTED", "This flight has already departed.")

    cutoff = config.cancellation.cutoff_hours_before_departure
    if hours_before < cutoff:
        return Eligibility(
            False,
            "TOO_CLOSE_TO_DEPARTURE",
            f"Cancellation is not allowed within {cutoff} hours of departure.",
        )

    return Eligibility(True, "OK", "This booking can be cancelled.")


def _full_refund(price_paid_inr: int, rule: str) -> RefundQuote:
    return RefundQuote(price_paid_inr, 100, price_paid_inr, 0, price_paid_inr, rule)


def calculate_refund(
    *,
    fare_type: str,
    price_paid_inr: int,
    booked_at: datetime,
    departs_at: datetime,
    flight_status: str,
    now: datetime,
    config: PolicyConfig,
) -> RefundQuote:
    """Call check_cancellation_eligibility first. This raises ValueError for
    inputs that make no sense (unknown fare, flight already departed)."""
    if price_paid_inr < 0:
        raise ValueError("price_paid_inr cannot be negative")
    if fare_type not in config.cancellation.fares:
        raise ValueError(f"Unknown fare type: {fare_type!r}")

    if flight_status == "cancelled":
        return _full_refund(price_paid_inr, "airline_cancelled")

    hours_before = hours_between(departs_at, now)
    grace = config.cancellation.grace_period
    if (
        hours_between(now, booked_at) <= grace.hours_after_booking
        and hours_before >= grace.min_days_before_departure * 24
    ):
        return _full_refund(price_paid_inr, "grace_period")

    fare = config.cancellation.fares[fare_type]
    for tier in fare.tiers:  # validated: highest threshold first
        if hours_before >= tier.min_hours_before:
            gross = price_paid_inr * tier.refund_percent // 100  # integer maths, floors
            fee = min(fare.fee_inr, gross)  # fee can never push the refund below zero
            return RefundQuote(
                price_paid_inr,
                tier.refund_percent,
                gross,
                fee,
                gross - fee,
                f"tier_{tier.min_hours_before}h",
            )

    raise ValueError("Flight has already departed; no refund can be calculated")