"""Fixed ticket rules. The LLM never chooses priority, team or status."""

from typing import Literal, get_args

Category = Literal[
    "refund_dispute", "cancellation_issue", "booking_problem", "baggage", "flight_disruption",
    "special_assistance", "technical_issue", "policy_question_unanswered", "other",
]
CATEGORIES = get_args(Category)

PRIORITIES = ("low", "medium", "high", "urgent")

BASE_PRIORITY = {
    "refund_dispute": "medium", "cancellation_issue": "medium", "booking_problem": "medium",
    "baggage": "medium", "flight_disruption": "high", "special_assistance": "high",
    "technical_issue": "low", "policy_question_unanswered": "low", "other": "low",
}

TEAM_BY_CATEGORY = {
    "refund_dispute": "Refunds", "cancellation_issue": "Refunds", "booking_problem": "Reservations",
    "baggage": "Baggage Services", "flight_disruption": "Operations Support",
    "special_assistance": "Accessibility Services", "technical_issue": "Technical Support",
    "policy_question_unanswered": "General Support", "other": "General Support",
}

HIGH_WITHIN_HOURS = 24
URGENT_WITHIN_HOURS = 3


def compute_priority(category: str, *, hours_to_departure: float | None,
                     flight_cancelled_by_airline: bool, automatic: bool) -> str:
    """Deterministic: the same facts always give the same priority. Rules only raise it."""
    level = PRIORITIES.index(BASE_PRIORITY[category])
    if automatic:
        level = max(level, 1)  # system failures are at least medium
    if flight_cancelled_by_airline:
        level = max(level, 2)  # at least high
    if hours_to_departure is not None and hours_to_departure > 0:  # flight hasn't left yet
        if hours_to_departure <= URGENT_WITHIN_HOURS:
            level = 3
        elif hours_to_departure <= HIGH_WITHIN_HOURS:
            level = max(level, 2)
    return PRIORITIES[level]