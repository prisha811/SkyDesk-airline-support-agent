from datetime import datetime

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import init_db, make_engine
from app.models import Airport, Booking, Flight, User
from app.security import hash_password, verify_password

DEP = datetime(2026, 1, 20, 8, 0)
ARR = datetime(2026, 1, 20, 10, 0)


@pytest.fixture
def session(tmp_path):
    engine = make_engine(f"sqlite:///{tmp_path / 'test.db'}")
    init_db(engine)
    with Session(engine) as s:
        s.add_all([Airport(code="DEL", city="Delhi", name="Delhi Airport"),
                   Airport(code="BOM", city="Mumbai", name="Mumbai Airport")])
        s.add(User(email="a@example.com", full_name="A", password_hash="x"))
        s.commit()
        yield s
    engine.dispose()


def make_flight(**overrides):
    fields = dict(flight_no="SK1", origin_code="DEL", destination_code="BOM", departs_at=DEP,
                  arrives_at=ARR, price_inr=5000, seats_total=100, seats_available=50)
    fields.update(overrides)
    return Flight(**fields)


def make_booking(**overrides):
    fields = dict(reference="R1", user_id=1, flight_id=1, fare_type="saver",
                  price_paid_inr=5000, status="confirmed", booked_at=DEP)
    fields.update(overrides)
    return Booking(**fields)


def expect_rejected(session, obj):
    session.add(obj)
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()


def test_duplicate_email_rejected(session):
    expect_rejected(session, User(email="a@example.com", full_name="B", password_hash="y"))


def test_flight_same_origin_and_destination_rejected(session):
    expect_rejected(session, make_flight(destination_code="DEL"))


def test_flight_arriving_before_departure_rejected(session):
    expect_rejected(session, make_flight(arrives_at=datetime(2026, 1, 20, 7, 0)))


def test_flight_more_available_seats_than_total_rejected(session):
    expect_rejected(session, make_flight(seats_available=101))


def test_flight_unknown_airport_rejected_by_foreign_key(session):
    expect_rejected(session, make_flight(origin_code="XXX"))


def test_booking_for_missing_user_rejected_by_foreign_key(session):
    session.add(make_flight())
    session.commit()
    expect_rejected(session, make_booking(user_id=999))


def test_booking_invalid_fare_rejected(session):
    session.add(make_flight())
    session.commit()
    expect_rejected(session, make_booking(fare_type="business"))


def test_cancelled_booking_requires_cancelled_at(session):
    session.add(make_flight())
    session.commit()
    expect_rejected(session, make_booking(status="cancelled"))  # cancelled_at missing


def test_valid_booking_is_accepted(session):
    session.add(make_flight())
    session.commit()
    session.add(make_booking())
    session.commit()
    assert session.query(Booking).count() == 1


def test_password_hash_roundtrip():
    stored = hash_password("correct horse")
    assert stored != "correct horse"
    assert verify_password("correct horse", stored)
    assert not verify_password("wrong", stored)
    assert not verify_password("anything", "not-a-valid-hash")