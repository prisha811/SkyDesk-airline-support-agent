"""The tool registry and the ONE function that runs tools: run_tool().
Order of checks: known tool -> valid JSON -> valid arguments -> run -> audit log."""

import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Callable

from pydantic import BaseModel, ValidationError

from app.models import AuditLog
from app.tools import handlers, schemas
from app.tools.base import ToolContext, ToolError

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args_model: type[BaseModel]
    handler: Callable[[ToolContext, Any], dict]


TOOLS: dict[str, ToolSpec] = {
    t.name: t
    for t in [
        ToolSpec(
            "search_flights",
            "Search one-way flights between two airports on a date. Returns up to 10 available "
            "flights (prices in INR, times in UTC).",
            schemas.SearchFlightsArgs,
            handlers.search_flights,
        ),
        ToolSpec(
            "get_flight_details",
            "Get details of one flight by flight_id (from search_flights or get_booking_details).",
            schemas.GetFlightDetailsArgs,
            handlers.get_flight_details,
        ),
        ToolSpec(
            "get_user_bookings",
            "List the logged-in user's own bookings, newest first. Takes no user id.",
            schemas.GetUserBookingsArgs,
            handlers.get_user_bookings,
        ),
        ToolSpec(
            "get_booking_details",
            "Get full details of ONE of the logged-in user's bookings by booking reference.",
            schemas.GetBookingDetailsArgs,
            handlers.get_booking_details,
        ),
        ToolSpec(
            "check_flight_status",
            "Get the SIMULATED status of a flight (scheduled, delayed or cancelled) by flight_id. "
            "Not real-time.",
            schemas.CheckFlightStatusArgs,
            handlers.check_flight_status,
        ),
        ToolSpec(
            "check_cancellation_eligibility",
            "Check whether one of the user's bookings can be cancelled. Cancels nothing.",
            schemas.CheckCancellationEligibilityArgs,
            handlers.check_cancellation_eligibility,
        ),
        ToolSpec(
            "calculate_refund",
            "Calculate the refund the user would get if they cancelled a booking. A quote only; "
            "cancels nothing.",
            schemas.CalculateRefundArgs,
            handlers.calculate_refund,
        ),
        ToolSpec(
            "propose_cancellation",
            "Start a cancellation for one of the user's bookings. It does NOT cancel: it records "
            "the refund amount and the app then asks the user to confirm. Only call this when the "
            "user clearly wants to cancel.",
            schemas.ProposeCancellationArgs,
            handlers.propose_cancellation,
        ),
        ToolSpec(
            "search_policy_docs",
            "Search the airline's policy documents (baggage, check-in, cancellation and refund "
            "rules, delays, special assistance). Returns excerpts with source ids to cite. "
            "General rules only; use calculate_refund for one booking's refund.",
            schemas.SearchPolicyDocsArgs,
            handlers.search_policy_docs,
        ),
        ToolSpec(
            "create_support_ticket",
            "Record a support ticket for a human team. Use when the user asks for a person or you "
            "cannot solve their problem with tools and policy. You choose only the category; "
            "priority and team are set by the system.",
            schemas.CreateSupportTicketArgs,
            handlers.create_support_ticket,
        ),
    ]
}

def _compact(node):
    """Drop noisy 'title' keys from the JSON schema (fewer tokens per LLM call)."""
    if isinstance(node, dict):
        return {k: _compact(v) for k, v in node.items() if k != "title"}
    if isinstance(node, list):
        return [_compact(x) for x in node]
    return node


def tool_definitions() -> list[dict]:
    """The tool list in the format the LLM API expects."""
    return [
        {
            "type": "function",
            "function": {
                "name": t.name,
                "description": t.description,
                "parameters": _compact(t.args_model.model_json_schema()),
            },
        }
        for t in TOOLS.values()
    ]


def _err(code: str, message: str) -> dict:
    return {"ok": False, "error": {"code": code, "message": message}}


def _execute(name: str, raw_arguments: str, ctx: ToolContext) -> dict:
    spec = TOOLS.get(name)
    if spec is None:
        return _err("UNKNOWN_TOOL", f"There is no tool named '{name}'. Available: {', '.join(TOOLS)}.")

    try:
        payload = json.loads(raw_arguments or "{}")
    except json.JSONDecodeError:
        return _err("INVALID_JSON", "Arguments must be a valid JSON object.")
    if not isinstance(payload, dict):
        return _err("INVALID_JSON", "Arguments must be a JSON object.")

    try:
        args = spec.args_model.model_validate(payload)
    except ValidationError as exc:
        problems = [
            f"{'.'.join(str(p) for p in e['loc']) or 'arguments'}: {e['msg']}"
            for e in exc.errors(include_url=False, include_context=False, include_input=False)
        ]
        return _err("INVALID_ARGUMENTS", "; ".join(problems))

    try:
        return {"ok": True, "data": spec.handler(ctx, args)}
    except ToolError as exc:
        return _err(exc.code, exc.message)
    except Exception:
        logger.exception("Tool %s failed unexpectedly", name)
        ctx.session.rollback()
        # Don't leak internals to the model (or the user).
        return _err("TOOL_FAILURE", "The tool failed unexpectedly. Please try again later.")


def _audit(ctx: ToolContext, name: str, raw_arguments: str, outcome: str, started: float) -> None:
    try:
        ctx.session.add(
            AuditLog(
                user_id=ctx.user_id,
                tool_name=name[:50],
                arguments_json=(raw_arguments or "")[:500],
                outcome=outcome[:40],
                duration_ms=int((time.perf_counter() - started) * 1000),
            )
        )
        ctx.session.commit()
    except Exception:
        ctx.session.rollback()
        logger.exception("Could not write audit log")


def run_tool(name: str, raw_arguments: str, ctx: ToolContext) -> dict:
    started = time.perf_counter()
    result = _execute(name, raw_arguments, ctx)
    outcome = "ok" if result["ok"] else result["error"]["code"]
    _audit(ctx, name, raw_arguments, outcome, started)
    return result