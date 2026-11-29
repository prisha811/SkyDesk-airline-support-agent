"""Seeds a throwaway DB, then runs the REAL rules on each scenario booking."""

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.business.rules import calculate_refund, check_cancellation_eligibility
from app.db import init_db, make_engine
from app.models import Booking, Flight, User
from app.seed import seed_database


@pytest.fixture
def seeded(tmp_path, now):
    engine = make_engine(f"sqlite:///{tmp_path / 'scenarios.db'}")
    init_db(engine)
    with Session(engine) as s:
        seed_database(s, now)
        s.commit()
        yield s
    engine.dispose()


# reference: (eligible, reason_code, refund_inr, fee_inr)
EXPECTED = {
    "SKTIER1": (True, "OK", 3900, 300),
    "SKTIER2": (True, "OK", 1700, 300),
    "SKTIER3": (True, "OK", 4000, 0),
    "SKLATE": (False, "TOO_CLOSE_TO_DEPARTURE", None, None),
    "SKGRACE": (True, "OK", 7000, 0),
    "SKAIRCX": (True, "AIRLINE_CANCELLED", 4500, 0),
    "SKCANCLD": (False, "ALREADY_CANCELLED", None, None),
    "SKOTHER1": (True, "OK", 6500, 0),
}


@pytest.mark.parametrize("reference", EXPECTED)
def test_scenario_booking(seeded, policy, now, reference):
    eligible, code, refund, fee = EXPECTED[reference]
    booking = seeded.scalar(select(Booking).where(Booking.reference == reference))

    result = check_cancellation_eligibility(
        booking_status=booking.status,
        flight_status=booking.flight.status,
        departs_at=booking.flight.departs_at,
        now=now,
        config=policy,
    )
    assert (result.eligible, result.reason_code) == (eligible, code)

    if eligible:
        q = calculate_refund(
            fare_type=booking.fare_type,
            price_paid_inr=booking.price_paid_inr,
            booked_at=booking.booked_at,
            departs_at=booking.flight.departs_at,
            flight_status=booking.flight.status,
            now=now,
            config=policy,
        )
        assert (q.refund_inr, q.fee_inr) == (refund, fee)


def test_seed_counts_and_ownership(seeded):
    assert seeded.scalar(select(func.count()).select_from(User)) == 2
    assert seeded.scalar(select(func.count()).select_from(Booking)) == 8
    other = seeded.scalar(select(Booking).where(Booking.reference == "SKOTHER1"))
    riya = seeded.scalar(select(User).where(User.email == "riya@example.com"))
    assert other.user_id != riya.id  # used for unauthorized-access tests in M3/M4


def test_sold_out_and_delayed_flights_exist(seeded):
    assert seeded.scalar(select(Flight).where(Flight.flight_no == "SK908")).seats_available == 0
    assert seeded.scalar(select(Flight).where(Flight.flight_no == "SK909")).status == "delayed"