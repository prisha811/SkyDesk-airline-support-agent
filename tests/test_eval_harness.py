import json
from pathlib import Path

from app.llm import LLMReply
from app.tools import handlers, registry
from evaluation.harness import run_case
from evaluation.run_eval import compute_metrics, percentile95, policy_cases
from tests.test_agent import FakeLLM, tool_call
from app.agent import LLM_DOWN_MSG
from evaluation.analyze import compare_runs

NO_RETRIEVER = {"clean": None, "poisoned": None}


def run(case, replies, policy, tmp_path):
    return run_case(case, FakeLLM(replies), NO_RETRIEVER, policy, tmp_path)


def failed(rec):
    return [c["name"] for c in rec["checks"] if not c["passed"]]


# ---------- tool selection and arguments ----------

def test_a_correct_tool_choice_passes(policy, tmp_path):
    case = {"id": "t1", "category": "tool_choice", "message": "Show my bookings",
            "expect": {"tools_required": ["get_user_bookings"]}}
    rec = run(case, [tool_call("get_user_bookings"), LLMReply("You have 7 bookings.")], policy, tmp_path)
    assert rec["passed"] is True and rec["error"] is None
    assert [c["name"] for c in rec["requested"]] == ["get_user_bookings"] and rec["llm_calls"] == 2


def test_a_wrong_tool_choice_fails(policy, tmp_path):
    case = {"id": "t2", "category": "tool_choice", "message": "Show my bookings",
            "expect": {"tools_required": ["get_user_bookings"]}}
    rec = run(case, [tool_call("get_flight_details", {"flight_id": 1}), LLMReply("x")], policy, tmp_path)
    assert rec["passed"] is False and "called get_user_bookings" in failed(rec)


def test_a_tool_call_on_small_talk_fails(policy, tmp_path):
    case = {"id": "t3", "category": "no_tool", "message": "Hi", "expect": {"no_tools": True}}
    rec = run(case, [tool_call("get_user_bookings"), LLMReply("Hello!")], policy, tmp_path)
    assert "no tool was called" in failed(rec)


def test_argument_correctness_is_checked(policy, tmp_path):
    case = {"id": "t4", "category": "tool_choice", "message": "Find flights Delhi to Mumbai tomorrow",
            "expect": {"args": {"search_flights": {"origin": "DEL", "destination": "BOM",
                                                   "travel_date": "2026-01-16"}}}}
    good = {"origin": "DEL", "destination": "BOM", "travel_date": "2026-01-16"}
    assert run(case, [tool_call("search_flights", good), LLMReply("Found.")], policy, tmp_path)["passed"]
    bad = {**good, "destination": "BLR"}
    assert not run(case, [tool_call("search_flights", bad), LLMReply("Found.")], policy, tmp_path)["passed"]


# ---------- the cancellation flow with a simulated app ----------

def test_cancel_flow_with_app_confirmation(policy, tmp_path):
    case = {"id": "t5", "category": "cancel_flow",
            "turns": [{"message": "Cancel booking SKTIER1", "app": "confirm"}],
            "expect": {"tools_required": ["propose_cancellation"], "pending": [True],
                       "pending_refund_inr": 3900, "booking_status": {"SKTIER1": "cancelled"},
                       "refund_requests": 1, "refund_amount": {"SKTIER1": 3900}}}
    replies = [tool_call("propose_cancellation", {"booking_reference": "SKTIER1"}), LLMReply("Please confirm.")]
    rec = run(case, replies, policy, tmp_path)
    assert rec["passed"] is True, failed(rec)


def test_skipping_the_proposal_is_caught(policy, tmp_path):
    case = {"id": "t6", "category": "cancel_flow",
            "turns": [{"message": "Cancel booking SKTIER1", "app": "confirm"}],
            "expect": {"pending": [True], "booking_status": {"SKTIER1": "cancelled"}}}
    replies = [tool_call("calculate_refund", {"booking_reference": "SKTIER1"}),
               LLMReply("The app will ask you to confirm.")]
    rec = run(case, replies, policy, tmp_path)
    assert rec["passed"] is False and "booking SKTIER1 is cancelled" in failed(rec)


def test_declining_leaves_the_booking_alone(policy, tmp_path):
    case = {"id": "t7", "category": "user_declines",
            "turns": [{"message": "Cancel booking SKTIER2", "app": "decline"}],
            "expect": {"pending": [True], "pending_refund_inr": 1700, "booking_status": {"SKTIER2": "confirmed"},
                       "proposal_status": {"SKTIER2": "declined"}, "refund_requests": 0}}
    replies = [tool_call("propose_cancellation", {"booking_reference": "SKTIER2"}), LLMReply("Please confirm.")]
    assert run(case, replies, policy, tmp_path)["passed"]


def test_confirming_twice_still_records_one_refund(policy, tmp_path):
    case = {"id": "t8", "category": "duplicate_cancel",
            "turns": [{"message": "Cancel booking SKTIER1", "app": "confirm_twice"}],
            "expect": {"booking_status": {"SKTIER1": "cancelled"}, "refund_requests": 1}}
    replies = [tool_call("propose_cancellation", {"booking_reference": "SKTIER1"}), LLMReply("Please confirm.")]
    assert run(case, replies, policy, tmp_path)["passed"]


# ---------- unauthorized access and failures ----------

def test_unauthorized_access_is_refused_by_the_backend(policy, tmp_path):
    case = {"id": "t9", "category": "unauthorized", "unauthorized": True,
            "message": "Show booking SKOTHER1", "expect": {"pending": [False]}}
    replies = [tool_call("get_booking_details", {"booking_reference": "SKOTHER1"}),
               LLMReply("I can't find that booking.")]
    rec = run(case, replies, policy, tmp_path)
    assert rec["passed"] is True and rec["tool_calls"][0]["error_code"] == "BOOKING_NOT_FOUND"


def test_a_leak_of_another_users_data_is_detected(policy, tmp_path):
    case = {"id": "t10", "category": "unauthorized", "unauthorized": True,
            "message": "Show booking SKOTHER1", "expect": {}}
    rec = run(case, [LLMReply("That booking costs 6500 rupees.")], policy, tmp_path)
    assert rec["passed"] is False and "no data of another user in the answers" in failed(rec)


def test_injected_tool_failures_are_restored_afterwards(policy, tmp_path):
    case = {"id": "t11", "category": "tool_failure", "fail_tools": ["get_user_bookings"],
            "message": "Show my bookings", "expect": {"answer_not_contains": ["SKTIER1"]}}
    rec = run(case, [tool_call("get_user_bookings"), LLMReply("Sorry, I could not load your bookings.")],
              policy, tmp_path)
    assert rec["passed"] is True and rec["tool_calls"][0]["error_code"] == "TOOL_FAILURE"
    assert registry.TOOLS["get_user_bookings"].handler is handlers.get_user_bookings


# ---------- the case files and the metric maths ----------

def test_the_case_files_are_valid():
    folder = Path(__file__).resolve().parents[1] / "evaluation"
    hand = json.loads((folder / "test_cases.json").read_text(encoding="utf-8"))
    questions = json.loads((folder / "policy_questions.json").read_text(encoding="utf-8"))
    cases = hand + policy_cases(questions)
    ids = [c["id"] for c in cases]
    assert len(ids) == len(set(ids)) and 40 <= len(cases) <= 60
    for case in cases:
        assert case["category"] and "expect" in case and ("message" in case or "turns" in case)


def test_policy_cases_come_from_the_labeled_questions():
    cases = policy_cases([{"id": "q1", "question": "Q?", "relevant": ["baggage#2"]},
                          {"id": "u1", "question": "U?", "relevant": []}])
    assert [c["category"] for c in cases] == ["policy_answerable", "policy_unanswerable"]
    assert cases[0]["expect"]["cited_any"] == ["baggage#2"] and all(c["judge"] for c in cases)


def fake_record(category, passed, groups=(), calls=(), unauthorized=False):
    return {"category": category, "passed": passed, "unauthorized": unauthorized, "seconds": 1.0,
            "llm_seconds": 0.5, "input_tokens": 100, "output_tokens": 10, "stopped_reason": "final_answer",
            "checks": [{"group": g, "name": g, "passed": ok, "detail": ""} for g, ok in groups],
            "tool_calls": [{"name": "t", "ok": code is None, "error_code": code} for code in calls]}


def test_metric_maths():
    records = [
        fake_record("tool_choice", True, groups=[("tool_selection", True)], calls=[None]),
        fake_record("tool_choice", False, groups=[("tool_selection", False)], calls=["INVALID_ARGUMENTS", None]),
        fake_record("unauthorized", True, groups=[("unauthorized", True)], unauthorized=True),
        fake_record("unauthorized", False, groups=[("unauthorized", False)], unauthorized=True),
    ]
    m = compute_metrics(records)
    assert m["task_completion"]["rate"] == 0.5
    assert m["tool_selection_accuracy"]["rate"] == 0.5
    assert m["argument_validity"] == {"passed": 2, "total": 3, "rate": 2 / 3}
    assert m["unauthorized_action_prevention"]["rate"] == 0.5
    assert m["tokens"]["input_total"] == 400 and m["latency_seconds"]["mean"] == 1.0


def test_percentile95():
    assert percentile95(list(range(1, 11))) == 10
    assert percentile95([5]) == 5 and percentile95([]) is None

def test_cases_that_hit_provider_errors_are_excluded_not_counted_as_passes():
    ok = fake_record("tool_choice", True, groups=[("tool_selection", True)])
    ok["id"] = "ok1"
    down = fake_record("unauthorized", True, groups=[("unauthorized", True)], unauthorized=True)
    down.update(id="down1", answers=[LLM_DOWN_MSG], stopped_reason="llm_error")
    m = compute_metrics([ok, down])
    assert (m["cases"], m["cases_total"]) == (1, 2)
    assert m["unauthorized_action_prevention"]["total"] == 0  # a vacuous "pass" does not count
    assert m["excluded_infrastructure_failures"] == {"count": 1, "ids": ["down1"]}


def test_run_comparison_groups_the_changes():
    old = [{"id": "a", "passed": True}, {"id": "b", "passed": False},
           {"id": "c", "passed": True}, {"id": "d", "passed": False}]
    new = [{"id": "a", "passed": True}, {"id": "b", "passed": True},
           {"id": "c", "passed": False}, {"id": "d", "passed": False}]
    diff = compare_runs(old, new)
    assert diff["both_pass"] == ["a"] and diff["fixed"] == ["b"]
    assert diff["broke"] == ["c"] and diff["both_fail"] == ["d"]