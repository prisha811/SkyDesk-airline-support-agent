from datetime import datetime
from app.business.tickets import CATEGORIES

from sqlalchemy import CheckConstraint, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.timeutil import utcnow
from sqlalchemy import CheckConstraint, ForeignKey, Index, String, Text, UniqueConstraint


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True)
    full_name: Mapped[str] = mapped_column(String(100))
    password_hash: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class Airport(Base):
    __tablename__ = "airports"
    __table_args__ = (CheckConstraint("length(code) = 3", name="ck_airports_code_len"),)

    code: Mapped[str] = mapped_column(String(3), primary_key=True)
    city: Mapped[str] = mapped_column(String(100))
    name: Mapped[str] = mapped_column(String(150))


class Flight(Base):
    __tablename__ = "flights"
    __table_args__ = (
        UniqueConstraint("flight_no", "departs_at", name="uq_flights_no_departure"),
        CheckConstraint("origin_code <> destination_code", name="ck_flights_diff_airports"),
        CheckConstraint("arrives_at > departs_at", name="ck_flights_times"),
        CheckConstraint("price_inr > 0", name="ck_flights_price"),
        CheckConstraint(
            "seats_available >= 0 AND seats_available <= seats_total",
            name="ck_flights_seats",
        ),
        CheckConstraint(
            "status IN ('scheduled', 'delayed', 'cancelled')", name="ck_flights_status"
        ),
        Index("ix_flights_search", "origin_code", "destination_code", "departs_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    flight_no: Mapped[str] = mapped_column(String(10))
    origin_code: Mapped[str] = mapped_column(ForeignKey("airports.code"))
    destination_code: Mapped[str] = mapped_column(ForeignKey("airports.code"))
    departs_at: Mapped[datetime]
    arrives_at: Mapped[datetime]
    price_inr: Mapped[int]
    seats_total: Mapped[int]
    seats_available: Mapped[int]
    status: Mapped[str] = mapped_column(String(10), default="scheduled")


class Booking(Base):
    __tablename__ = "bookings"
    __table_args__ = (
        CheckConstraint("fare_type IN ('saver', 'flex')", name="ck_bookings_fare"),
        CheckConstraint("price_paid_inr >= 0", name="ck_bookings_price"),
        CheckConstraint("status IN ('confirmed', 'cancelled')", name="ck_bookings_status"),
        CheckConstraint(
            "(status = 'cancelled' AND cancelled_at IS NOT NULL) OR "
            "(status = 'confirmed' AND cancelled_at IS NULL)",
            name="ck_bookings_cancel_consistency",
        ),
        Index("ix_bookings_user_id", "user_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    reference: Mapped[str] = mapped_column(String(8), unique=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    flight_id: Mapped[int] = mapped_column(ForeignKey("flights.id"))
    fare_type: Mapped[str] = mapped_column(String(10))
    price_paid_inr: Mapped[int]
    status: Mapped[str] = mapped_column(String(10), default="confirmed")
    booked_at: Mapped[datetime] = mapped_column(default=utcnow)
    cancelled_at: Mapped[datetime | None] = mapped_column(default=None)

    user: Mapped[User] = relationship()
    flight: Mapped[Flight] = relationship()
    passengers: Mapped[list["Passenger"]] = relationship(back_populates="booking")


class Passenger(Base):
    __tablename__ = "passengers"

    id: Mapped[int] = mapped_column(primary_key=True)
    booking_id: Mapped[int] = mapped_column(ForeignKey("bookings.id"))
    full_name: Mapped[str] = mapped_column(String(100))
    seat: Mapped[str | None] = mapped_column(String(4), default=None)

    booking: Mapped[Booking] = relationship(back_populates="passengers")


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    tool_name: Mapped[str] = mapped_column(String(50))
    arguments_json: Mapped[str] = mapped_column(Text)
    outcome: Mapped[str] = mapped_column(String(40))
    duration_ms: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class Cancellation(Base):
    __tablename__ = "cancellations"
    __table_args__ = (
        CheckConstraint(
            "status IN ('proposed', 'completed', 'declined', 'expired')",
            name="ck_cancellations_status",
        ),
        CheckConstraint(
            "refund_percent BETWEEN 0 AND 100 AND gross_refund_inr >= 0 "
            "AND fee_inr >= 0 AND refund_inr >= 0",
            name="ck_cancellations_amounts",
        ),
        Index("ix_cancellations_booking_id", "booking_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    booking_id: Mapped[int] = mapped_column(ForeignKey("bookings.id"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    status: Mapped[str] = mapped_column(String(10), default="proposed")
    refund_percent: Mapped[int]
    gross_refund_inr: Mapped[int]
    fee_inr: Mapped[int]
    refund_inr: Mapped[int]
    rule_applied: Mapped[str] = mapped_column(String(30))
    created_at: Mapped[datetime]
    expires_at: Mapped[datetime]
    confirmed_at: Mapped[datetime | None] = mapped_column(default=None)


class RefundRequest(Base):
    __tablename__ = "refund_requests"
    __table_args__ = (CheckConstraint("amount_inr > 0", name="ck_refund_requests_amount"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    # UNIQUE: the database itself refuses a second refund for the same booking.
    booking_id: Mapped[int] = mapped_column(ForeignKey("bookings.id"), unique=True)
    cancellation_id: Mapped[int] = mapped_column(ForeignKey("cancellations.id"))
    amount_inr: Mapped[int]
    status: Mapped[str] = mapped_column(String(10), default="requested")
    created_at: Mapped[datetime]

class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        CheckConstraint("role IN ('user', 'assistant', 'system')", name="ck_messages_role"),
        Index("ix_messages_conversation_id", "conversation_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id"))
    role: Mapped[str] = mapped_column(String(10))
    content: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

class SupportTicket(Base):
    __tablename__ = "support_tickets"
    __table_args__ = (
        CheckConstraint("category IN (" + ", ".join(f"'{c}'" for c in CATEGORIES) + ")",
                        name="ck_tickets_category"),
        CheckConstraint("priority IN ('low', 'medium', 'high', 'urgent')", name="ck_tickets_priority"),
        CheckConstraint("status IN ('open', 'in_progress', 'resolved', 'closed')",
                        name="ck_tickets_status"),
        Index("ix_support_tickets_user_id", "user_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    category: Mapped[str] = mapped_column(String(30))
    description: Mapped[str] = mapped_column(Text)
    priority: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(12), default="open")
    assigned_team: Mapped[str] = mapped_column(String(30))
    booking_reference: Mapped[str | None] = mapped_column(String(8), default=None)
    created_at: Mapped[datetime]