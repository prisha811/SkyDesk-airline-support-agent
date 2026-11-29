import datetime as dt
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_db
from app.api.schemas import BookingDetailOut, BookingSummaryOut, FlightOut, TicketOut
from app.models import User
from app.services import bookings as booking_service
from app.services import flights as flight_service
from app.timeutil import utcnow

from app.services import tickets as ticket_service

router = APIRouter(tags=["data"])


@router.get("/health")
def health(request: Request):
    try:
        with request.app.state.session_factory() as session:
            session.execute(text("SELECT 1"))
    except Exception:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    return {"status": "ok"}


@router.get("/flights", response_model=list[FlightOut])
def search_flights(
    origin: str = Query(min_length=3, max_length=3),
    destination: str = Query(min_length=3, max_length=3),
    travel_date: dt.date = Query(alias="date"),
    max_price: int = Query(default=0, ge=0),
    sort_by: Literal["price", "departure"] = "price",
    user: User = Depends(get_current_user),
    session: Session = Depends(get_db),
):
    return flight_service.search_flights(
        session, origin=origin.upper(), destination=destination.upper(),
        travel_date=travel_date, max_price=max_price, sort_by=sort_by, now=utcnow())


@router.get("/bookings", response_model=list[BookingSummaryOut])
def my_bookings(status: Literal["any", "confirmed", "cancelled"] = "any",
                user: User = Depends(get_current_user), session: Session = Depends(get_db)):
    return booking_service.list_user_bookings(session, user.id, status)


@router.get("/bookings/{reference}", response_model=BookingDetailOut)
def booking_details(reference: str, user: User = Depends(get_current_user),
                    session: Session = Depends(get_db)):
    booking = booking_service.get_owned_booking(session, user.id, reference.upper())
    return booking_service.booking_detail(booking)

@router.get("/tickets", response_model=list[TicketOut])
def my_tickets(user: User = Depends(get_current_user), session: Session = Depends(get_db)):
    return ticket_service.list_tickets(session, user.id)