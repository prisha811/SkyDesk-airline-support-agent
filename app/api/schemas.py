from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")  # unknown fields (e.g. a forged "history") -> 422


class RegisterRequest(_Request):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=255)
    password: str = Field(min_length=8, max_length=128)
    full_name: str = Field(min_length=1, max_length=100)


class LoginRequest(_Request):
    email: str = Field(max_length=255)
    password: str = Field(max_length=128)


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    email: str
    full_name: str  # note: the password hash is never part of any response


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class ChatRequest(_Request):
    message: str = Field(min_length=1, max_length=1000)
    conversation_id: int | None = None


class SourceOut(BaseModel):
    id: str
    title: str
    section: str
    text: str = ""


class CardOut(BaseModel):
    kind: str
    data: dict[str, Any]


class PendingActionOut(BaseModel):
    type: str
    proposal_id: int
    booking_reference: str
    refund_inr: int
    fee_inr: int
    expires_at_utc: str

class TicketOut(BaseModel):
    id: int
    category: str
    description: str
    priority: str
    status: str
    assigned_team: str
    booking_reference: str | None
    created_at_utc: str

class ChatResponse(BaseModel):
    conversation_id: int
    answer: str
    cards: list[CardOut]
    sources: list[SourceOut]
    invalid_citations: list[str]
    pending_action: PendingActionOut | None
    needs_escalation: bool
    stopped_reason: str
    ticket: TicketOut | None = None
    notices: list[str] = []

class ActionBody(_Request):
    conversation_id: int | None = None


class ActionResponse(BaseModel):
    status: str
    message: str
    result: dict[str, Any] | None = None


class FlightOut(BaseModel):
    flight_id: int
    flight_no: str
    origin: str
    destination: str
    departs_at_utc: str
    arrives_at_utc: str
    price_inr: int
    seats_left: int
    status: str


class BookingSummaryOut(BaseModel):
    booking_reference: str
    flight_no: str
    route: str
    departs_at_utc: str
    fare_type: str
    status: str


class BookingDetailOut(BaseModel):
    booking_reference: str
    status: str
    fare_type: str
    price_paid_inr: int
    booked_at_utc: str
    cancelled_at_utc: str | None
    passengers: list[str]
    flight: FlightOut