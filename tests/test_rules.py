from datetime import timedelta

import pytest
from pydantic import ValidationError

from app.business.policy_config import PolicyConfig, load_policy_config
from app.business.rules import calculate_refund, check_cancellation_eligibility
from tests.conftest import POLICY_DICT


def eligibility(policy, now, hours_before=100, booking_status="confirmed", flight_status="scheduled"):
    return check_cancellation_eligibility(
        booking_status=booking_status,
        flight_status=flight_status,
        departs_at=now + timedelta(hours=hours_before),
        now=now,
        config=policy,
    )


def quote(policy, now, fare="saver", price=6000, hours_before=100, booked_hours_ago=120,
          flight_status="scheduled"):
    return calculate_refund(
        fare_type=fare,
        price_paid_inr=price,
        booked_at=now - timedelta(hours=booked_hours_ago),
        departs_at=now + timedelta(hours=hours_before),
        flight_status=flight_status,
        now=now,
        config=policy,
    )


@pytest.mark.parametrize(
    "hours_before, booking_status, flight_status, eligible, code",
    [
        (100, "confirmed", "scheduled", True, "OK"),
        (2, "confirmed", "scheduled", True, "OK"),  # exactly at the cutoff is allowed
        (1.99, "confirmed", "scheduled", False, "TOO_CLOSE_TO_DEPARTURE"),
        (0, "confirmed", "scheduled", False, "FLIGHT_DEPARTED"),
        (-5, "confirmed", "scheduled", False, "FLIGHT_DEPARTED"),
        (100, "cancelled", "scheduled", False, "ALREADY_CANCELLED"),
        (1, "confirmed", "cancelled", True, "AIRLINE_CANCELLED"),
        (-5, "confirmed", "cancelled", True, "AIRLINE_CANCELLED"),
        (100, "cancelled", "cancelled", False, "ALREADY_CANCELLED"),  # booking status wins
    ],
)
def test_eligibility(policy, now, hours_before, booking_status, flight_status, eligible, code):
    result = eligibility(policy, now, hours_before, booking_status, flight_status)
    assert result.eligible is eligible
    assert result.reason_code == code


@pytest.mark.parametrize(
    "fare, price, hours_before, booked_hours_ago, flight_status, refund, fee, rule",
    [
        ("saver", 6000, 100, 120, "scheduled", 3900, 300, "tier_72h"),
        ("saver", 6000, 72, 120, "scheduled", 3900, 300, "tier_72h"),  # boundary is inclusive
        ("saver", 6000, 71.9, 120, "scheduled", 2100, 300, "tier_24h"),
        ("saver", 5000, 30, 72, "scheduled", 1700, 300, "tier_24h"),
        ("saver", 5000, 24, 72, "scheduled", 1700, 300, "tier_24h"),
        ("saver", 5000, 23, 72, "scheduled", 0, 0, "tier_0h"),
        ("flex", 8000, 100, 120, "scheduled", 8000, 0, "tier_72h"),
        ("flex", 8000, 30, 120, "scheduled", 6400, 0, "tier_24h"),
        ("flex", 8000, 5, 48, "scheduled", 4000, 0, "tier_0h"),
        ("saver", 7000, 240, 2, "scheduled", 7000, 0, "grace_period"),
        ("saver", 7000, 240, 24, "scheduled", 7000, 0, "grace_period"),  # boundary inclusive
        ("saver", 7000, 240, 25, "scheduled", 4600, 300, "tier_72h"),  # grace expired
        ("saver", 7000, 167, 2, "scheduled", 4600, 300, "tier_72h"),  # flight too soon for grace
        ("saver", 7000, 168, 2, "scheduled", 7000, 0, "grace_period"),
        ("saver", 4500, 48, 48, "cancelled", 4500, 0, "airline_cancelled"),
        ("saver", 200, 100, 120, "scheduled", 0, 140, "tier_72h"),  # fee capped at gross refund
        ("saver", 999, 100, 120, "scheduled", 399, 300, "tier_72h"),  # 999*70//100 = 699 (floors)
    ],
)
def test_refund(policy, now, fare, price, hours_before, booked_hours_ago, flight_status,
                refund, fee, rule):
    q = quote(policy, now, fare, price, hours_before, booked_hours_ago, flight_status)
    assert (q.refund_inr, q.fee_inr, q.rule_applied) == (refund, fee, rule)


def test_refund_is_never_negative_or_above_price(policy, now):
    for fare in ("saver", "flex"):
        for price in (0, 1, 99, 300, 301, 5000, 12345):
            for hours_before in (0.5, 1, 2, 23.9, 24, 71.9, 72, 168, 500):
                for booked_hours_ago in (1, 24, 25, 200):
                    q = quote(policy, now, fare, price, hours_before, booked_hours_ago)
                    assert 0 <= q.refund_inr <= price
                    assert q.refund_inr + q.fee_inr == q.gross_refund_inr


def test_unknown_fare_raises(policy, now):
    with pytest.raises(ValueError):
        quote(policy, now, fare="business")


def test_departed_flight_raises(policy, now):
    with pytest.raises(ValueError):
        quote(policy, now, hours_before=-1)


def test_config_rejects_unsorted_tiers():
    bad = {**POLICY_DICT}
    bad["cancellation"] = {**POLICY_DICT["cancellation"], "fares": {
        "saver": {"fee_inr": 0, "tiers": [
            {"min_hours_before": 24, "refund_percent": 40},
            {"min_hours_before": 72, "refund_percent": 70},
            {"min_hours_before": 0, "refund_percent": 0},
        ]}}}
    with pytest.raises(ValidationError):
        PolicyConfig.model_validate(bad)


def test_config_rejects_missing_zero_tier():
    bad = {**POLICY_DICT}
    bad["cancellation"] = {**POLICY_DICT["cancellation"], "fares": {
        "saver": {"fee_inr": 0, "tiers": [{"min_hours_before": 24, "refund_percent": 40}]}}}
    with pytest.raises(ValidationError):
        PolicyConfig.model_validate(bad)


def test_real_yaml_file_loads_and_is_valid():
    config = load_policy_config()
    assert set(config.cancellation.fares) == {"saver", "flex"}