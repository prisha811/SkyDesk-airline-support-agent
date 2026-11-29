import json
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.agent import run_agent
from app.business.tickets import CATEGORIES, compute_priority
from app.errors import AppError
from app.llm import LLMReply
from app.models import SupportTicket
from app.services import tickets
from app.tools.registry import run_tool
from tests.test_agent import FakeLLM, tool_call


def create(ctx, category="refund_dispute", description="My refund looks wrong.", booking=None,
           automatic=False, at=None):
    return tickets.create_ticket(ctx.session, ctx.user_id, category=category, description=description,
                                 now=at or ctx.now, booking_reference=booking, automatic=automatic)


def count(session):
    return session.scalar(select(func.count()).select_from(SupportTicket))


def priority(category="other", hours=None, cancelled=False, automatic=False):
    return compute_priority(category, hours_to_departure=hours,
                            flight_cancelled_by_airline=cancelled, automatic=automatic)


# ---------- the fixed rules ----------

@pytest.mark.parametrize("category, expected", [
    ("refund_dispute", "medium"), ("cancellation_issue", "medium"), ("booking_problem", "medium"),
    ("baggage", "medium"), ("flight_disruption", "high"), ("special_assistance", "high"),
    ("technical_issue", "low"), ("policy_question_unanswered", "low"), ("other", "low"),
])
def test_base_priority_depends_only_on_the_category(category, expected):
    assert priority(category) == expected


@pytest.mark.parametrize("hours, expected", [
    (100, "low"), (24.01, "low"), (24, "high"), (3.01, "high"), (3, "urgent"), (0.5, "urgent"),
    (0, "low"), (-5, "low"),  # a flight that has already left does not raise the priority
])
def test_a_nearby_departure_raises_priority(hours, expected):
    assert priority("other", hours=hours) == expected


def test_airline_cancelled_flight_is_at_least_high():
    assert priority("other", cancelled=True) == "high"


def test_automatic_tickets_are_at_least_medium():
    assert priority("technical_issue", automatic=True) == "medium"
    assert priority("other", automatic=True) == "medium"


def test_rules_only_raise_priority():
    assert priority("flight_disruption", hours=100, automatic=True) == "high"


# ---------- creating tickets ----------

def test_a_ticket_has_the_fixed_fields_and_rule_based_values(riya_ctx):
    ticket, created = create(riya_ctx, "baggage", "My bag arrived damaged.")
    assert created is True
    assert (ticket.user_id, ticket.category, ticket.status) == (riya_ctx.user_id, "baggage", "open")
    assert (ticket.priority, ticket.assigned_team) == ("medium", "Baggage Services")
    assert ticket.created_at == riya_ctx.now and ticket.id is not None


def test_a_booking_departing_soon_makes_the_ticket_urgent(riya_ctx):
    ticket, _ = create(riya_ctx, "booking_problem", "Name spelled wrongly on my ticket.", booking="SKLATE")
    assert ticket.priority == "urgent" and ticket.booking_reference == "SKLATE"
    far, _ = create(riya_ctx, "booking_problem", "Name spelled wrongly on my ticket.", booking="SKTIER1")
    assert far.priority == "medium"


def test_airline_cancelled_flight_raises_the_ticket_priority(riya_ctx):
    ticket, _ = create(riya_ctx, "refund_dispute", "Where is my refund?", booking="SKAIRCX")
    assert ticket.priority == "high"


def test_cannot_open_a_ticket_about_someone_elses_booking(riya_ctx):
    with pytest.raises(AppError) as err:
        create(riya_ctx, booking="SKOTHER1")
    assert err.value.code == "BOOKING_NOT_FOUND" and count(riya_ctx.session) == 0


def test_same_complaint_twice_returns_the_existing_ticket(riya_ctx):
    first, created_first = create(riya_ctx)
    second, created_second = create(riya_ctx)
    assert (created_first, created_second) == (True, False)
    assert first.id == second.id and count(riya_ctx.session) == 1


def test_different_booking_or_a_later_time_is_a_new_ticket(riya_ctx):
    a, _ = create(riya_ctx, booking="SKTIER1")
    b, _ = create(riya_ctx, booking="SKTIER2")
    later, created = create(riya_ctx, booking="SKTIER1", at=riya_ctx.now + timedelta(minutes=31))
    assert len({a.id, b.id, later.id}) == 3 and created is True


def test_daily_ticket_limit(riya_ctx):
    for category in CATEGORIES[:5]:
        create(riya_ctx, category)
    with pytest.raises(AppError) as err:
        create(riya_ctx, CATEGORIES[5])
    assert err.value.code == "TICKET_LIMIT"
    _, created = create(riya_ctx, CATEGORIES[0])  # a duplicate still returns the existing ticket
    assert created is False


def test_list_shows_only_my_tickets_newest_first(riya_ctx, kabir_ctx):
    create(riya_ctx, "baggage")
    create(riya_ctx, "other")
    create(kabir_ctx, "refund_dispute")
    mine = tickets.list_tickets(riya_ctx.session, riya_ctx.user_id)
    assert [t["category"] for t in mine] == ["other", "baggage"]
    assert len(tickets.list_tickets(kabir_ctx.session, kabir_ctx.user_id)) == 1


# ---------- automatic escalation ----------

def test_auto_escalation_creates_a_medium_technical_ticket(riya_ctx):
    ticket = tickets.auto_escalate(riya_ctx.session, riya_ctx.user_id, "x" * 400,
                                   "too_many_errors", riya_ctx.now)
    assert (ticket.category, ticket.priority, ticket.assigned_team) == (
        "technical_issue", "medium", "Technical Support")
    assert "too_many_errors" in ticket.description
    assert "x" * 300 in ticket.description and "x" * 301 not in ticket.description  # message is truncated
    again = tickets.auto_escalate(riya_ctx.session, riya_ctx.user_id, "hello?", "llm_error", riya_ctx.now)
    assert again.id == ticket.id  # repeated failures do not spam tickets


# ---------- the LLM-facing tool ----------

def tool(ctx, **args):
    return run_tool("create_support_ticket", json.dumps(args), ctx)


def test_tool_records_a_ticket_and_the_rules_set_the_priority(riya_ctx):
    r = tool(riya_ctx, category="flight_disruption", description="My flight was moved twice.",
             booking_reference="sklate")
    assert r["ok"] and r["data"]["priority"] == "urgent"
    assert r["data"]["assigned_team"] == "Operations Support"
    assert riya_ctx.ticket["id"] == r["data"]["ticket_id"]
    assert "RECORDED" in r["data"]["message"]


@pytest.mark.parametrize("extra", [{"priority": "urgent"}, {"assigned_team": "Executives"}, {"status": "closed"}])
def test_the_model_cannot_choose_priority_team_or_status(riya_ctx, extra):
    r = tool(riya_ctx, category="other", description="Please help me with this.", **extra)
    assert r["ok"] is False and r["error"]["code"] == "INVALID_ARGUMENTS"


def test_tool_rejects_unknown_categories_and_tiny_descriptions(riya_ctx):
    assert tool(riya_ctx, category="vip_upgrade", description="Give me an upgrade please.")["ok"] is False
    assert tool(riya_ctx, category="other", description="help")["ok"] is False


def test_tool_respects_booking_ownership(riya_ctx):
    r = tool(riya_ctx, category="other", description="Please look at this booking.",
             booking_reference="SKOTHER1")
    assert r["error"]["code"] == "BOOKING_NOT_FOUND"


def test_agent_result_carries_the_created_ticket(riya_ctx):
    llm = FakeLLM([tool_call("create_support_ticket",
                             {"category": "baggage", "description": "My bag was damaged on arrival."}),
                   LLMReply("I recorded a ticket.")])
    result = run_agent("my bag is damaged", [], riya_ctx, llm)
    assert result.ticket["status"] == "open" and result.ticket["assigned_team"] == "Baggage Services"