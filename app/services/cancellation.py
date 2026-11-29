"""Cancellation operations. Plain functions: they take a session, the user id (from the
backend, never the LLM), the time and the policy. The LLM can only reach propose_cancellation()
(through a tool). confirm_cancellation() is called by the APP after the user confirms."""

import json
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.business.policy_config import PolicyConfig
from app.business.rules import calculate_refund, check_cancellation_eligibility
from app.errors import AppError
from app.models import AuditLog, Booking, Cancellation, Flight, RefundRequest
from app.services.bookings import get_owned_booking

PROPOSAL_TTL = timedelta(minutes=10)


def _evaluate(booking: Booking, now: datetime, policy: PolicyConfig):
    flight = booking.flight
    eligibility = check_cancellation_eligibility(
        booking_status=booking.status,
        flight_status=flight.status,
        departs_at=flight.departs_at,
        now=now,
        config=policy,
    )
    quote = None
    if eligibility.eligible:
        quote = calculate_refund(
            fare_type=booking.fare_type,
            price_paid_inr=booking.price_paid_inr,
            booked_at=booking.booked_at,
            departs_at=flight.departs_at,
            flight_status=flight.status,
            now=now,
            config=policy,
        )
    return eligibility, quote


def evaluate_cancellation(session: Session, user_id: int, reference: str,
                          now: datetime, policy: PolicyConfig):
    booking = get_owned_booking(session, user_id, reference)
    eligibility, quote = _evaluate(booking, now, policy)
    return booking, eligibility, quote


def _audit(session: Session, user_id: int, action: str, proposal_id: int, outcome: str) -> None:
    """User-side actions are audited too. duration_ms is 0 because it isn't measured here."""
    try:
        session.add(AuditLog(user_id=user_id, tool_name=action,
                             arguments_json=json.dumps({"proposal_id": proposal_id}),
                             outcome=outcome[:40], duration_ms=0))
        session.commit()
    except Exception:
        session.rollback()


def propose_cancellation(session: Session, user_id: int, reference: str,
                         now: datetime, policy: PolicyConfig) -> Cancellation:
    """Records a proposal with the quoted refund. Cancels NOTHING."""
    booking, eligibility, quote = evaluate_cancellation(session, user_id, reference, now, policy)
    if not eligibility.eligible:
        raise AppError(eligibility.reason_code, eligibility.message)

    # Only one live proposal per booking: a newer one replaces older ones.
    for old in session.scalars(select(Cancellation).where(
            Cancellation.booking_id == booking.id, Cancellation.status == "proposed")):
        old.status = "expired"

    proposal = Cancellation(
        booking_id=booking.id, user_id=user_id, status="proposed",
        refund_percent=quote.refund_percent, gross_refund_inr=quote.gross_refund_inr,
        fee_inr=quote.fee_inr, refund_inr=quote.refund_inr, rule_applied=quote.rule_applied,
        created_at=now, expires_at=now + PROPOSAL_TTL,
    )
    session.add(proposal)
    session.commit()
    return proposal


def _owned_proposal(session: Session, user_id: int, proposal_id: int) -> Cancellation:
    proposal = session.scalar(select(Cancellation).where(
        Cancellation.id == proposal_id, Cancellation.user_id == user_id))
    if proposal is None:
        raise AppError("PROPOSAL_NOT_FOUND", "No such cancellation request for your account.")
    return proposal


def _verify_and_report(session: Session, proposal_id: int, replay: bool) -> dict:
    """VERIFY: forget everything cached in memory and re-read the database."""
    session.expire_all()
    proposal = session.get(Cancellation, proposal_id)
    booking = session.get(Booking, proposal.booking_id)
    refund = session.scalar(select(RefundRequest).where(RefundRequest.booking_id == booking.id))

    refund_ok = (refund is None and proposal.refund_inr == 0) or (
        refund is not None and refund.amount_inr == proposal.refund_inr)
    if not (booking.status == "cancelled" and booking.cancelled_at is not None
            and proposal.status == "completed" and refund_ok):
        raise AppError("VERIFICATION_FAILED",
                       "The cancellation could not be verified. Please contact support.")
    return {
        "booking_reference": booking.reference,
        "booking_status": booking.status,
        "refund_inr": proposal.refund_inr,
        "refund_status": refund.status if refund else "none",
        "replay": replay,
    }


def _confirm(session: Session, user_id: int, proposal_id: int,
             now: datetime, policy: PolicyConfig) -> dict:
    proposal = _owned_proposal(session, user_id, proposal_id)

    if proposal.status == "completed":  # idempotent replay: same answer, no new effects
        return _verify_and_report(session, proposal.id, replay=True)
    if proposal.status != "proposed":
        raise AppError("PROPOSAL_NOT_ACTIVE",
                       "This cancellation request is no longer active. Please start again.")
    if now > proposal.expires_at:
        proposal.status = "expired"
        session.commit()
        raise AppError("PROPOSAL_EXPIRED", "This cancellation request expired. Please start again.")

    booking = session.get(Booking, proposal.booking_id)
    eligibility, quote = _evaluate(booking, now, policy)  # re-check at the moment of use
    if not eligibility.eligible:
        proposal.status = "expired"
        session.commit()
        raise AppError(eligibility.reason_code, eligibility.message)
    if (quote.refund_inr, quote.fee_inr) != (proposal.refund_inr, proposal.fee_inr):
        old_amount = proposal.refund_inr
        proposal.status = "expired"
        session.commit()
        raise AppError("QUOTE_CHANGED",
                       f"The refund changed from INR {old_amount} to INR {quote.refund_inr} "
                       "because time has passed. Please ask to cancel again to review the new amount.")

    try:  # ONE transaction: all of it happens, or none of it
        booking.status = "cancelled"
        booking.cancelled_at = now
        booking.flight.seats_available = Flight.seats_available + len(booking.passengers)
        proposal.status = "completed"
        proposal.confirmed_at = now
        if proposal.refund_inr > 0:
            session.add(RefundRequest(booking_id=booking.id, cancellation_id=proposal.id,
                                      amount_inr=proposal.refund_inr, status="requested",
                                      created_at=now))
        session.commit()
    except IntegrityError:
        session.rollback()  # undoes the status change, the seat release and the refund row
        booking = session.get(Booking, proposal.booking_id)
        if booking.status == "cancelled":
            raise AppError("ALREADY_CANCELLED",
                           "This booking was already cancelled; no second refund was created.")
        raise AppError("CANCEL_FAILED",
                       "The cancellation could not be completed and nothing was changed. "
                       "Please try again or contact support.")

    return _verify_and_report(session, proposal.id, replay=False)


def confirm_cancellation(session: Session, user_id: int, proposal_id: int,
                         now: datetime, policy: PolicyConfig) -> dict:
    """Called by the APP after the USER confirms. Never exposed to the LLM."""
    try:
        result = _confirm(session, user_id, proposal_id, now, policy)
    except AppError as exc:
        _audit(session, user_id, "user:confirm_cancellation", proposal_id, exc.code)
        raise
    _audit(session, user_id, "user:confirm_cancellation", proposal_id,
           "ok_replay" if result["replay"] else "ok")
    return result


def decline_cancellation(session: Session, user_id: int, proposal_id: int) -> None:
    proposal = _owned_proposal(session, user_id, proposal_id)
    if proposal.status == "completed":
        raise AppError("ALREADY_CANCELLED", "This booking is already cancelled.")
    if proposal.status == "proposed":
        proposal.status = "declined"
        session.commit()
    _audit(session, user_id, "user:decline_cancellation", proposal_id, "ok")


def describe_outcome(result: dict) -> str:
    """Honest wording, written by us (not the LLM)."""
    ref = result["booking_reference"]
    if result["replay"]:
        text = f"Booking {ref} was already cancelled. No second refund was created. "
    else:
        text = f"Booking {ref} is cancelled (checked again in the database). "
    if result["refund_inr"] > 0:
        return text + (f"A refund of INR {result['refund_inr']} has been requested and recorded "
                       "for processing. This demo does not move real money.")
    return text + "No refund is due under the policy."

def proposal_message(action: dict) -> str:
    """The wording shown when a cancellation is proposed. Written by the BACKEND, so it is always accurate."""
    return (f"I've prepared the cancellation of booking {action['booking_reference']}. "
            f"If you go ahead, a refund of INR {action['refund_inr']} will be requested "
            f"(the cancellation fee of INR {action['fee_inr']} is already deducted). "
            "Nothing is cancelled yet: press 'Confirm cancellation' below to proceed, "
            "or 'Keep my booking' to stop.")