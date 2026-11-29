import json
from datetime import timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.errors import AppError
from app.models import AuditLog, Booking, Cancellation, RefundRequest
from app.services.cancellation import (
    PROPOSAL_TTL, confirm_cancellation, decline_cancellation, describe_outcome,
    propose_cancellation)
from app.tools.registry import TOOLS, run_tool


def booking_of(session, ref):
    return session.scalar(select(Booking).where(Booking.reference == ref))


def count(session, model):
    return session.scalar(select(func.count()).select_from(model))


def propose(ctx, ref="SKTIER1"):
    return propose_cancellation(ctx.session, ctx.user_id, ref, ctx.now, ctx.policy)


def confirm(ctx, proposal, at=None):
    return confirm_cancellation(ctx.session, ctx.user_id, proposal.id, at or ctx.now, ctx.policy)


def tool(ctx, name, **args):
    return run_tool(name, json.dumps(args), ctx)


def move_departure(ctx, ref, **delta):
    """Test helper: change when a booking's flight departs, relative to 'now'."""
    flight = booking_of(ctx.session, ref).flight
    flight.departs_at = ctx.now + timedelta(**delta)
    flight.arrives_at = flight.departs_at + timedelta(hours=2)
    ctx.session.commit()


# ---------- the happy path ----------

def test_proposing_does_not_cancel_anything(riya_ctx):
    p = propose(riya_ctx)
    assert (p.status, p.refund_inr, p.fee_inr, p.rule_applied) == ("proposed", 3900, 300, "tier_72h")
    assert booking_of(riya_ctx.session, "SKTIER1").status == "confirmed"
    assert count(riya_ctx.session, RefundRequest) == 0


def test_confirm_cancels_records_refund_and_verifies(riya_ctx):
    s = riya_ctx.session
    seats_before = booking_of(s, "SKTIER1").flight.seats_available
    result = confirm(riya_ctx, propose(riya_ctx))

    booking = booking_of(s, "SKTIER1")
    assert booking.status == "cancelled" and booking.cancelled_at == riya_ctx.now
    assert booking.flight.seats_available == seats_before + 1
    refund = s.scalar(select(RefundRequest).where(RefundRequest.booking_id == booking.id))
    assert (refund.amount_inr, refund.status) == (3900, "requested")
    assert result["refund_inr"] == 3900 and result["replay"] is False

    text = describe_outcome(result).lower()
    assert "requested" in text and "transferred" not in text and "refunded" not in text


@pytest.mark.parametrize("ref, refund, rule", [
    ("SKAIRCX", 4500, "airline_cancelled"),
    ("SKGRACE", 7000, "grace_period"),
    ("SKTIER3", 4000, "tier_0h"),
])
def test_scenarios_quote_the_expected_refund(riya_ctx, ref, refund, rule):
    p = propose(riya_ctx, ref)
    assert (p.refund_inr, p.rule_applied) == (refund, rule)


def test_zero_refund_still_cancels_but_records_no_refund(riya_ctx):
    move_departure(riya_ctx, "SKTIER2", hours=10)  # saver, under 24h -> 0%
    p = propose(riya_ctx, "SKTIER2")
    assert p.refund_inr == 0
    result = confirm(riya_ctx, p)
    assert booking_of(riya_ctx.session, "SKTIER2").status == "cancelled"
    assert count(riya_ctx.session, RefundRequest) == 0
    assert "No refund is due" in describe_outcome(result)


# ---------- idempotency ----------

def test_confirming_twice_does_not_refund_or_release_seats_twice(riya_ctx):
    s = riya_ctx.session
    p = propose(riya_ctx)
    first = confirm(riya_ctx, p)
    seats_after_first = booking_of(s, "SKTIER1").flight.seats_available

    second = confirm(riya_ctx, p)
    assert second["replay"] is True and second["refund_inr"] == first["refund_inr"]
    assert count(s, RefundRequest) == 1
    assert booking_of(s, "SKTIER1").flight.seats_available == seats_after_first
    assert "No second refund" in describe_outcome(second)

    rows = s.scalars(select(AuditLog).where(
        AuditLog.tool_name == "user:confirm_cancellation").order_by(AuditLog.id)).all()
    assert [r.outcome for r in rows] == ["ok", "ok_replay"]


def test_cannot_propose_again_after_cancelling(riya_ctx):
    confirm(riya_ctx, propose(riya_ctx))
    with pytest.raises(AppError) as err:
        propose(riya_ctx)
    assert err.value.code == "ALREADY_CANCELLED"


def test_database_itself_rejects_a_second_refund_for_one_booking(riya_ctx):
    s = riya_ctx.session
    p = propose(riya_ctx)
    confirm(riya_ctx, p)
    s.add(RefundRequest(booking_id=p.booking_id, cancellation_id=p.id, amount_inr=5,
                        status="requested", created_at=riya_ctx.now))
    with pytest.raises(IntegrityError):
        s.commit()
    s.rollback()


# ---------- things that must be refused ----------

@pytest.mark.parametrize("ref, code", [
    ("SKLATE", "TOO_CLOSE_TO_DEPARTURE"),
    ("SKCANCLD", "ALREADY_CANCELLED"),
])
def test_ineligible_bookings_cannot_be_proposed(riya_ctx, ref, code):
    with pytest.raises(AppError) as err:
        propose(riya_ctx, ref)
    assert err.value.code == code
    assert count(riya_ctx.session, Cancellation) == 0


def test_cannot_propose_for_someone_elses_booking(riya_ctx):
    with pytest.raises(AppError) as err:
        propose(riya_ctx, "SKOTHER1")
    assert err.value.code == "BOOKING_NOT_FOUND"


def test_cannot_confirm_someone_elses_proposal(riya_ctx, kabir_ctx):
    p = propose(riya_ctx)
    with pytest.raises(AppError) as err:
        confirm(kabir_ctx, p)
    assert err.value.code == "PROPOSAL_NOT_FOUND"
    assert booking_of(riya_ctx.session, "SKTIER1").status == "confirmed"


def test_expired_proposal_cannot_be_confirmed(riya_ctx):
    p = propose(riya_ctx)
    with pytest.raises(AppError) as err:
        confirm(riya_ctx, p, at=riya_ctx.now + PROPOSAL_TTL + timedelta(minutes=1))
    assert err.value.code == "PROPOSAL_EXPIRED"
    assert booking_of(riya_ctx.session, "SKTIER1").status == "confirmed"


def test_a_newer_proposal_replaces_the_older_one(riya_ctx):
    first = propose(riya_ctx)
    second = propose(riya_ctx)
    with pytest.raises(AppError) as err:
        confirm(riya_ctx, first)
    assert err.value.code == "PROPOSAL_NOT_ACTIVE"
    assert confirm(riya_ctx, second)["replay"] is False


def test_declined_proposal_cannot_be_confirmed(riya_ctx):
    p = propose(riya_ctx)
    decline_cancellation(riya_ctx.session, riya_ctx.user_id, p.id)
    with pytest.raises(AppError) as err:
        confirm(riya_ctx, p)
    assert err.value.code == "PROPOSAL_NOT_ACTIVE"
    assert booking_of(riya_ctx.session, "SKTIER1").status == "confirmed"


def test_refund_change_while_waiting_forces_a_new_confirmation(riya_ctx):
    move_departure(riya_ctx, "SKTIER2", hours=24, minutes=5)  # just over the 24h tier boundary
    p = propose(riya_ctx, "SKTIER2")
    assert p.refund_inr == 1700
    with pytest.raises(AppError) as err:  # 9 minutes later the flight is under 24h away
        confirm(riya_ctx, p, at=riya_ctx.now + timedelta(minutes=9))
    assert err.value.code == "QUOTE_CHANGED"
    assert booking_of(riya_ctx.session, "SKTIER2").status == "confirmed"


# ---------- transactions ----------

def test_failed_cancellation_is_rolled_back_completely(riya_ctx):
    s = riya_ctx.session
    seats_before = booking_of(s, "SKTIER1").flight.seats_available
    p = propose(riya_ctx)
    # Simulate "a refund for this booking already exists": UNIQUE(booking_id) will reject ours.
    s.add(RefundRequest(booking_id=p.booking_id, cancellation_id=p.id, amount_inr=1,
                        status="requested", created_at=riya_ctx.now))
    s.commit()

    with pytest.raises(AppError) as err:
        confirm(riya_ctx, p)
    assert err.value.code == "CANCEL_FAILED"

    booking = booking_of(s, "SKTIER1")
    assert booking.status == "confirmed" and booking.cancelled_at is None
    assert booking.flight.seats_available == seats_before
    assert s.get(Cancellation, p.id).status == "proposed"


# ---------- the LLM-facing tools ----------

def test_no_llm_tool_can_cancel_or_confirm():
    assert not {"cancel_booking", "confirm_cancellation", "execute_cancellation"} & set(TOOLS)


def test_calculate_refund_tool_is_a_quote_only(riya_ctx):
    r = tool(riya_ctx, "calculate_refund", booking_reference="SKTIER1")
    assert r["ok"] and r["data"]["refund_inr"] == 3900
    assert booking_of(riya_ctx.session, "SKTIER1").status == "confirmed"


def test_eligibility_tool_reports_the_reason(riya_ctx):
    r = tool(riya_ctx, "check_cancellation_eligibility", booking_reference="SKLATE")
    assert r["ok"] and r["data"]["eligible"] is False
    assert r["data"]["reason_code"] == "TOO_CLOSE_TO_DEPARTURE"


def test_calculate_refund_tool_errors_when_not_eligible(riya_ctx):
    r = tool(riya_ctx, "calculate_refund", booking_reference="SKLATE")
    assert r["ok"] is False and r["error"]["code"] == "TOO_CLOSE_TO_DEPARTURE"


def test_propose_tool_asks_the_app_to_confirm_and_hides_the_proposal_id(riya_ctx):
    r = tool(riya_ctx, "propose_cancellation", booking_reference="SKTIER1")
    assert r["ok"] and r["data"]["status"] == "AWAITING_USER_CONFIRMATION"
    assert "proposal_id" not in json.dumps(r)
    assert riya_ctx.pending_action["booking_reference"] == "SKTIER1"
    assert booking_of(riya_ctx.session, "SKTIER1").status == "confirmed"


@pytest.mark.parametrize("name", [
    "check_cancellation_eligibility", "calculate_refund", "propose_cancellation"])
def test_cancel_tools_respect_ownership(riya_ctx, name):
    r = tool(riya_ctx, name, booking_reference="SKOTHER1")
    assert r["error"]["code"] == "BOOKING_NOT_FOUND"

def test_quote_tool_tells_the_model_how_to_start_a_cancellation(riya_ctx):
    r = tool(riya_ctx, "calculate_refund", booking_reference="SKTIER1")
    assert "propose_cancellation" in r["data"]["next_step"]