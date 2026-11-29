from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.business.rules import hours_between
from app.business.tickets import CATEGORIES, TEAM_BY_CATEGORY, compute_priority
from app.errors import AppError
from app.models import SupportTicket
from app.services.bookings import get_owned_booking
from app.timeutil import iso

MAX_TICKETS_PER_DAY = 5
DEDUPE_WINDOW = timedelta(minutes=30)


def ticket_dict(t: SupportTicket) -> dict:
    return {
        "id": t.id,
        "category": t.category,
        "description": t.description,
        "priority": t.priority,
        "status": t.status,
        "assigned_team": t.assigned_team,
        "booking_reference": t.booking_reference,
        "created_at_utc": iso(t.created_at),
    }


def create_ticket(session: Session, user_id: int, *, category: str, description: str, now: datetime,
                  booking_reference: str | None = None,
                  automatic: bool = False) -> tuple[SupportTicket, bool]:
    """Returns (ticket, created). created=False means an identical open ticket already existed."""
    if category not in CATEGORIES:
        raise AppError("INVALID_CATEGORY", "Unknown ticket category.")

    reference = None
    hours = None
    flight_cancelled = False
    if booking_reference:
        booking = get_owned_booking(session, user_id, booking_reference)  # ownership check
        reference = booking.reference
        hours = hours_between(booking.flight.departs_at, now)
        flight_cancelled = booking.flight.status == "cancelled"

    same_booking = (SupportTicket.booking_reference == reference if reference
                    else SupportTicket.booking_reference.is_(None))
    existing = session.scalar(
        select(SupportTicket).where(
            SupportTicket.user_id == user_id,
            SupportTicket.category == category,
            same_booking,
            SupportTicket.status == "open",
            SupportTicket.created_at >= now - DEDUPE_WINDOW,
        ).order_by(SupportTicket.id.desc())
    )
    if existing is not None:  # idempotent: repeating the request must not create a duplicate
        return existing, False

    recent = session.scalar(select(func.count()).select_from(SupportTicket).where(
        SupportTicket.user_id == user_id, SupportTicket.created_at >= now - timedelta(days=1)))
    if recent >= MAX_TICKETS_PER_DAY:
        raise AppError("TICKET_LIMIT",
                       "The daily limit of support tickets has been reached. Please try again tomorrow.")

    ticket = SupportTicket(
        user_id=user_id,
        category=category,
        description=description.strip(),
        priority=compute_priority(category, hours_to_departure=hours,
                                  flight_cancelled_by_airline=flight_cancelled, automatic=automatic),
        status="open",
        assigned_team=TEAM_BY_CATEGORY[category],
        booking_reference=reference,
        created_at=now,
    )
    session.add(ticket)
    session.commit()
    return ticket, True


def auto_escalate(session: Session, user_id: int, user_message: str, stopped_reason: str,
                  now: datetime) -> SupportTicket | None:
    """Called by the BACKEND (no LLM) when the assistant had to stop. Never raises."""
    description = (f"Automatic ticket: the assistant stopped ({stopped_reason}). "
                   f"The user's last message was: {user_message[:300]}")
    try:
        ticket, _ = create_ticket(session, user_id, category="technical_issue",
                                  description=description, now=now, automatic=True)
    except AppError:
        return None
    return ticket


def list_tickets(session: Session, user_id: int) -> list[dict]:
    rows = session.scalars(select(SupportTicket).where(SupportTicket.user_id == user_id)
                           .order_by(SupportTicket.id.desc()).limit(20)).all()
    return [ticket_dict(t) for t in rows]