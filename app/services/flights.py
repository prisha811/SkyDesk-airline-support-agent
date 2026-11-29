from datetime import date, datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import Airport, Flight
from app.timeutil import iso


def flight_dict(f: Flight) -> dict:
    return {
        "flight_id": f.id,
        "flight_no": f.flight_no,
        "origin": f.origin_code,
        "destination": f.destination_code,
        "departs_at_utc": iso(f.departs_at),
        "arrives_at_utc": iso(f.arrives_at),
        "price_inr": f.price_inr,
        "seats_left": f.seats_available,
        "status": f.status,
    }


def get_flight(session: Session, flight_id: int) -> Flight:
    flight = session.get(Flight, flight_id)
    if flight is None:
        raise AppError("FLIGHT_NOT_FOUND", f"No flight with id {flight_id}.")
    return flight


def search_flights(session: Session, *, origin: str, destination: str, travel_date: date,
                   max_price: int, sort_by: str, now: datetime) -> list[dict]:
    for code in (origin, destination):
        if session.get(Airport, code) is None:
            raise AppError("UNKNOWN_AIRPORT", f"No airport with code {code}.")
    if origin == destination:
        raise AppError("SAME_AIRPORT", "Origin and destination must be different.")
    if travel_date < now.date():
        raise AppError("DATE_IN_PAST", "The travel date is in the past.")

    day_start = datetime.combine(travel_date, time.min)
    stmt = select(Flight).where(
        Flight.origin_code == origin,
        Flight.destination_code == destination,
        Flight.departs_at >= max(day_start, now),
        Flight.departs_at < day_start + timedelta(days=1),
        Flight.status != "cancelled",
        Flight.seats_available > 0,
    )
    if max_price > 0:
        stmt = stmt.where(Flight.price_inr <= max_price)
    order = Flight.price_inr if sort_by == "price" else Flight.departs_at
    return [flight_dict(f) for f in session.scalars(stmt.order_by(order).limit(10))]