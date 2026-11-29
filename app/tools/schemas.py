"""Pydantic models describing each tool's arguments. They do two jobs:
1) they become the JSON schema we show the LLM, 2) they VALIDATE what the LLM sends back."""

import datetime as dt
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from app.business.tickets import Category


class _Args(BaseModel):
    # extra="forbid": unexpected fields (for example a made-up user_id) are rejected.
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class SearchFlightsArgs(_Args):
    origin: str = Field(min_length=3, max_length=3, description="Origin airport IATA code, e.g. DEL")
    destination: str = Field(min_length=3, max_length=3, description="Destination airport IATA code, e.g. BOM")
    travel_date: dt.date = Field(description="Travel date in YYYY-MM-DD format")
    max_price: int = Field(default=0, ge=0, description="Maximum price in INR; 0 means no limit")
    sort_by: Literal["price", "departure"] = "price"

    @field_validator("origin", "destination")
    @classmethod
    def _uppercase(cls, value: str) -> str:
        return value.upper()


class GetFlightDetailsArgs(_Args):
    flight_id: int = Field(gt=0, description="Flight id from search_flights or get_booking_details")


class GetUserBookingsArgs(_Args):
    status: Literal["any", "confirmed", "cancelled"] = Field(
        default="any", description="Filter by booking status"
    )


class GetBookingDetailsArgs(_Args):
    booking_reference: str = Field(
        min_length=3, max_length=8, description="Booking reference, e.g. SKTIER1"
    )

    @field_validator("booking_reference")
    @classmethod
    def _uppercase(cls, value: str) -> str:
        return value.upper()


class CheckFlightStatusArgs(_Args):
    flight_id: int = Field(gt=0, description="Flight id from search_flights or get_booking_details")

class CheckCancellationEligibilityArgs(GetBookingDetailsArgs):
    pass


class CalculateRefundArgs(GetBookingDetailsArgs):
    pass


class ProposeCancellationArgs(GetBookingDetailsArgs):
    pass

class SearchPolicyDocsArgs(_Args):
    query: str = Field(min_length=3, max_length=300, description="The policy question, in plain words")
    top_k: int = Field(default=3, ge=1, le=5, description="How many excerpts to return")

class CreateSupportTicketArgs(_Args):
    category: Category = Field(description="The closest category for the problem")
    description: str = Field(min_length=10, max_length=500,
                             description="1 to 3 factual sentences. No passwords or payment details.")
    booking_reference: str = Field(default="", max_length=8,
                                   description="Related booking reference, or leave empty")

    @field_validator("booking_reference")
    @classmethod
    def _uppercase(cls, value: str) -> str:
        return value.upper()