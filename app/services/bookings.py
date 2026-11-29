from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import Booking
from app.services.flights import flight_dict
from app.timeutil import iso


def get_owned_booking(session: Session, user_id: int, reference: str) -> Booking:
    """Return the booking ONLY if it belongs to user_id. A booking that doesn't exist and
    one that belongs to someone else produce the exact same error."""
    booking = session.scalar(
        select(Booking).where(Booking.reference == reference, Booking.user_id == user_id)
    )
    if booking is None:
        raise AppError("BOOKING_NOT_FOUND", "No booking with that reference was found for your account.")
    return booking


def booking_summary(b: Booking) -> dict:
    return {
        "booking_reference": b.reference,
        "flight_no": b.flight.flight_no,
        "route": f"{b.flight.origin_code}-{b.flight.destination_code}",
        "departs_at_utc": iso(b.flight.departs_at),
        "fare_type": b.fare_type,
        "status": b.status,
    }


def list_user_bookings(session: Session, user_id: int, status: str = "any") -> list[dict]:
    stmt = select(Booking).where(Booking.user_id == user_id)  # identity from the BACKEND
    if status != "any":
        stmt = stmt.where(Booking.status == status)
    bookings = session.scalars(stmt.order_by(Booking.booked_at.desc()).limit(20)).all()
    return [booking_summary(b) for b in bookings]


def booking_detail(b: Booking) -> dict:
    return {
        "booking_reference": b.reference,
        "status": b.status,
        "fare_type": b.fare_type,
        "price_paid_inr": b.price_paid_inr,
        "booked_at_utc": iso(b.booked_at),
        "cancelled_at_utc": iso(b.cancelled_at) if b.cancelled_at else None,
        "passengers": [p.full_name for p in b.passengers],
        "flight": flight_dict(b.flight),
    }