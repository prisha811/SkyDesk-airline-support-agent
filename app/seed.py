"""Creates fake data. Run:  python -m app.seed --reset
Everything here is synthetic: invented people, example.com emails, fictional policy."""

import argparse
import random
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import engine, get_session, init_db
from app.models import Airport, Base, Booking, Flight, Passenger, User
from app.security import hash_password
from app.timeutil import utcnow

DEMO_PASSWORD = "demo-pass-123"  # fake, for local demos only

AIRPORTS = [
    ("DEL", "Delhi"), ("BOM", "Mumbai"), ("BLR", "Bengaluru"),
    ("HYD", "Hyderabad"), ("MAA", "Chennai"), ("CCU", "Kolkata"),
]

# (origin, destination, duration in hours)
ROUTES = [
    ("DEL", "BOM", 2.0), ("BOM", "DEL", 2.0), ("DEL", "BLR", 2.75), ("BLR", "DEL", 2.75),
    ("BOM", "BLR", 1.75), ("BLR", "BOM", 1.75), ("DEL", "HYD", 2.25), ("HYD", "DEL", 2.25),
    ("DEL", "CCU", 2.25), ("CCU", "DEL", 2.25), ("MAA", "BLR", 1.0), ("BLR", "MAA", 1.0),
]
DEPARTURE_HOURS = [6, 13, 19]
DAYS_AHEAD = 10

USERS = [
    ("riya@example.com", "Riya Sharma"),
    ("kabir@example.com", "Kabir Mehta"),
]

# Hand-built flights so each case exists on purpose:
# flight_no: (origin, destination, departs in N hours, status, seats_available)
SCENARIO_FLIGHTS = {
    "SK901": ("DEL", "BOM", 100, "scheduled", 40),
    "SK902": ("DEL", "BLR", 30, "scheduled", 40),
    "SK903": ("BOM", "DEL", 5, "scheduled", 40),
    "SK904": ("BLR", "DEL", 1, "scheduled", 40),
    "SK905": ("DEL", "HYD", 240, "scheduled", 40),
    "SK906": ("DEL", "CCU", 48, "cancelled", 40),
    "SK907": ("DEL", "BOM", 120, "scheduled", 40),
    "SK908": ("DEL", "BOM", 72, "scheduled", 0),  # sold out
    "SK909": ("BOM", "BLR", 6, "delayed", 40),  # for the status tool later
}

# reference: (user email, flight_no, fare, price, booked N hours ago, status)
SCENARIO_BOOKINGS = {
    "SKTIER1": ("riya@example.com", "SK901", "saver", 6000, 120, "confirmed"),
    "SKTIER2": ("riya@example.com", "SK902", "saver", 5000, 72, "confirmed"),
    "SKTIER3": ("riya@example.com", "SK903", "flex", 8000, 48, "confirmed"),
    "SKLATE": ("riya@example.com", "SK904", "saver", 4000, 48, "confirmed"),
    "SKGRACE": ("riya@example.com", "SK905", "saver", 7000, 2, "confirmed"),
    "SKAIRCX": ("riya@example.com", "SK906", "saver", 4500, 48, "confirmed"),
    "SKCANCLD": ("riya@example.com", "SK907", "saver", 5500, 200, "cancelled"),
    "SKOTHER1": ("kabir@example.com", "SK907", "flex", 6500, 100, "confirmed"),
}


def seed_database(session: Session, now: datetime) -> None:
    rng = random.Random(42)  # fixed seed: same data every run

    for code, city in AIRPORTS:
        session.add(Airport(code=code, city=city, name=f"{city} Airport"))

    password_hash = hash_password(DEMO_PASSWORD)
    users = {}
    for email, full_name in USERS:
        users[email] = User(email=email, full_name=full_name, password_hash=password_hash)
        session.add(users[email])

    # Regular flights: every route, 3 departures a day, for the next 10 days.
    base_midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    flight_number = 100
    for origin, destination, duration in ROUTES:
        for day in range(1, DAYS_AHEAD + 1):
            for hour in DEPARTURE_HOURS:
                departs = base_midnight + timedelta(days=day, hours=hour)
                session.add(Flight(
                    flight_no=f"SK{flight_number}",
                    origin_code=origin,
                    destination_code=destination,
                    departs_at=departs,
                    arrives_at=departs + timedelta(hours=duration),
                    price_inr=rng.randrange(3000, 9001, 100),
                    seats_total=180,
                    seats_available=rng.randint(5, 60),
                ))
                flight_number += 1

    # Scenario flights
    flights = {}
    for flight_no, (origin, destination, hours, status, seats) in SCENARIO_FLIGHTS.items():
        departs = now + timedelta(hours=hours)
        flights[flight_no] = Flight(
            flight_no=flight_no,
            origin_code=origin,
            destination_code=destination,
            departs_at=departs,
            arrives_at=departs + timedelta(hours=2),
            price_inr=6000,
            seats_total=180,
            seats_available=seats,
            status=status,
        )
        session.add(flights[flight_no])

    # Scenario bookings (one passenger each; confirmed ones use up a seat)
    for reference, (email, flight_no, fare, price, hours_ago, status) in SCENARIO_BOOKINGS.items():
        user = users[email]
        booking = Booking(
            reference=reference,
            user=user,
            flight=flights[flight_no],
            fare_type=fare,
            price_paid_inr=price,
            status=status,
            booked_at=now - timedelta(hours=hours_ago),
            cancelled_at=(now - timedelta(hours=100)) if status == "cancelled" else None,
        )
        booking.passengers.append(Passenger(full_name=user.full_name))
        session.add(booking)
        if status == "confirmed":
            flights[flight_no].seats_available -= 1

    session.flush()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--reset", action="store_true", help="drop all tables first (DEV ONLY)")
    args = parser.parse_args()

    if args.reset:
        Base.metadata.drop_all(engine)
    init_db(engine)

    with get_session() as session:
        if session.scalar(select(func.count()).select_from(User)):
            print("Database already has data. Use --reset to rebuild it.")
            return
        seed_database(session, utcnow())

    with get_session() as session:
        for model in (Airport, User, Flight, Booking, Passenger):
            count = session.scalar(select(func.count()).select_from(model))
            print(f"{model.__tablename__}: {count}")
    print(f"Demo login (fake): riya@example.com / {DEMO_PASSWORD}")


if __name__ == "__main__":
    main()