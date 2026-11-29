import json

from sqlalchemy import select

from app.models import AuditLog, Flight
from app.tools.registry import run_tool, tool_definitions


def call(ctx, name, args=None):
    return run_tool(name, json.dumps(args or {}), ctx)


SEARCH = {"origin": "DEL", "destination": "BOM", "travel_date": "2026-01-16"}


def test_search_returns_cheapest_first(riya_ctx):
    r = call(riya_ctx, "search_flights", SEARCH)
    assert r["ok"] and r["data"]["count"] == 3
    prices = [f["price_inr"] for f in r["data"]["flights"]]
    assert prices == sorted(prices)


def test_search_accepts_lowercase_codes(riya_ctx):
    r = call(riya_ctx, "search_flights", {**SEARCH, "origin": "del"})
    assert r["ok"] and r["data"]["count"] == 3


def test_search_hides_sold_out_flights(riya_ctx):
    r = call(riya_ctx, "search_flights", {**SEARCH, "travel_date": "2026-01-18"})
    assert "SK908" not in [f["flight_no"] for f in r["data"]["flights"]]  # seats_available = 0


def test_search_hides_cancelled_flights(riya_ctx):
    r = call(riya_ctx, "search_flights", {"origin": "DEL", "destination": "CCU", "travel_date": "2026-01-17"})
    assert "SK906" not in [f["flight_no"] for f in r["data"]["flights"]]


def test_search_with_impossible_price_returns_empty_list_not_error(riya_ctx):
    r = call(riya_ctx, "search_flights", {**SEARCH, "max_price": 1})
    assert r["ok"] and r["data"]["count"] == 0


def test_search_route_with_no_flights(riya_ctx):
    r = call(riya_ctx, "search_flights", {"origin": "MAA", "destination": "CCU", "travel_date": "2026-01-16"})
    assert r["ok"] and r["data"]["count"] == 0


def test_search_unknown_airport(riya_ctx):
    r = call(riya_ctx, "search_flights", {**SEARCH, "origin": "XXX"})
    assert r["error"]["code"] == "UNKNOWN_AIRPORT"


def test_search_date_in_past(riya_ctx):
    r = call(riya_ctx, "search_flights", {**SEARCH, "travel_date": "2026-01-10"})
    assert r["error"]["code"] == "DATE_IN_PAST"


def test_user_sees_only_own_bookings(riya_ctx, kabir_ctx):
    riya = call(riya_ctx, "get_user_bookings")["data"]
    kabir = call(kabir_ctx, "get_user_bookings")["data"]
    assert riya["count"] == 7 and kabir["count"] == 1
    assert "SKOTHER1" not in [b["booking_reference"] for b in riya["bookings"]]
    assert call(riya_ctx, "get_user_bookings", {"status": "confirmed"})["data"]["count"] == 6


def test_owner_can_see_own_booking(riya_ctx):
    r = call(riya_ctx, "get_booking_details", {"booking_reference": "sktier1"})  # lowercase is fine
    assert r["ok"] and r["data"]["booking_reference"] == "SKTIER1"
    assert r["data"]["passengers"] == ["Riya Sharma"]
    assert r["data"]["flight"]["flight_no"] == "SK901"


def test_other_users_booking_looks_exactly_like_not_found(riya_ctx):
    other = call(riya_ctx, "get_booking_details", {"booking_reference": "SKOTHER1"})
    missing = call(riya_ctx, "get_booking_details", {"booking_reference": "ZZZZZZ"})
    assert other["ok"] is False and other["error"]["code"] == "BOOKING_NOT_FOUND"
    assert other == missing  # identical, so references can't be probed


def test_real_owner_can_see_that_booking(kabir_ctx):
    assert call(kabir_ctx, "get_booking_details", {"booking_reference": "SKOTHER1"})["ok"]


def test_llm_cannot_smuggle_in_a_user_id(riya_ctx):
    r = call(riya_ctx, "get_user_bookings", {"user_id": 2})
    assert r["ok"] is False and r["error"]["code"] == "INVALID_ARGUMENTS"


def test_no_tool_schema_exposes_user_id():
    for definition in tool_definitions():
        params = definition["function"]["parameters"]
        assert "user_id" not in params.get("properties", {})
        assert params.get("additionalProperties") is False


def test_unknown_tool_rejected(riya_ctx):
    assert call(riya_ctx, "delete_everything")["error"]["code"] == "UNKNOWN_TOOL"


def test_bad_json_and_bad_arguments_rejected(riya_ctx):
    assert run_tool("search_flights", "{not json", riya_ctx)["error"]["code"] == "INVALID_JSON"
    r = call(riya_ctx, "search_flights", {**SEARCH, "origin": "DELHI"})
    assert r["error"]["code"] == "INVALID_ARGUMENTS"


def test_flight_status_is_labelled_simulated(riya_ctx, db_session):
    flight_id = db_session.scalar(select(Flight.id).where(Flight.flight_no == "SK909"))
    r = call(riya_ctx, "check_flight_status", {"flight_id": flight_id})
    assert r["data"]["status"] == "delayed"
    assert "SIMULATED" in r["data"]["source"]


def test_every_call_is_audited(riya_ctx, db_session):
    call(riya_ctx, "get_user_bookings")
    call(riya_ctx, "delete_everything")
    call(riya_ctx, "search_flights", {**SEARCH, "origin": "DELHI"})
    rows = db_session.scalars(select(AuditLog).order_by(AuditLog.id)).all()
    assert [r.outcome for r in rows] == ["ok", "UNKNOWN_TOOL", "INVALID_ARGUMENTS"]
    assert all(r.user_id == riya_ctx.user_id for r in rows)