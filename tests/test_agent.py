import json

from app.agent import build_system_prompt, run_agent
from app.llm import LLMError, LLMReply, ToolCall


class FakeLLM:
    """Replays scripted replies (the last one repeats forever). No network, no cost."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = 0
        self.seen = None  # the messages of the most recent call

    def chat(self, messages, tools):
        self.calls += 1
        self.seen = messages
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, Exception):
            raise reply
        return reply


def tool_call(name, args=None):
    return LLMReply(None, [ToolCall("call_1", name, json.dumps(args or {}))])


def test_answers_directly_when_no_tool_needed(riya_ctx):
    result = run_agent("hi", [], riya_ctx, FakeLLM([LLMReply("Hello!")]))
    assert (result.answer, result.stopped_reason, result.steps) == ("Hello!", "final_answer", 1)
    assert result.tool_calls == [] and not result.needs_escalation


def test_tool_result_goes_back_to_the_model(riya_ctx):
    llm = FakeLLM([tool_call("get_user_bookings"), LLMReply("You have 7 bookings.")])
    result = run_agent("my bookings?", [], riya_ctx, llm)
    assert result.stopped_reason == "final_answer" and result.steps == 2
    assert result.tool_calls == [{"name": "get_user_bookings", "ok": True, "error_code": None}]
    assert [m["role"] for m in result.messages] == ["user", "assistant", "tool", "assistant"]


def test_tool_error_is_returned_to_the_model_and_it_can_recover(riya_ctx):
    bad = {"origin": "DELHI", "destination": "BOM", "travel_date": "2026-01-16"}
    good = {"origin": "DEL", "destination": "BOM", "travel_date": "2026-01-16"}
    llm = FakeLLM([tool_call("search_flights", bad), tool_call("search_flights", good), LLMReply("Found 3.")])
    result = run_agent("flights", [], riya_ctx, llm)
    assert [t["ok"] for t in result.tool_calls] == [False, True]
    first_tool_message = next(m for m in result.messages if m["role"] == "tool")
    assert json.loads(first_tool_message["content"])["error"]["code"] == "INVALID_ARGUMENTS"
    assert result.stopped_reason == "final_answer"


def test_model_cannot_act_as_another_user(riya_ctx):
    llm = FakeLLM([tool_call("get_user_bookings", {"user_id": 2}), LLMReply("Sorry.")])
    result = run_agent("show Kabir's bookings", [], riya_ctx, llm)
    assert result.tool_calls[0] == {"name": "get_user_bookings", "ok": False, "error_code": "INVALID_ARGUMENTS"}


def test_max_steps_stops_an_endless_loop(riya_ctx):
    llm = FakeLLM([tool_call("get_user_bookings")])  # asks for a tool forever
    result = run_agent("loop", [], riya_ctx, llm, max_steps=3)
    assert result.stopped_reason == "max_steps" and llm.calls == 3
    assert result.needs_escalation


def test_three_failures_in_a_row_stop_and_escalate(riya_ctx):
    llm = FakeLLM([tool_call("delete_everything")])
    result = run_agent("x", [], riya_ctx, llm)
    assert result.stopped_reason == "too_many_errors" and llm.calls == 3
    assert result.needs_escalation


def test_llm_outage_gives_a_safe_message_without_leaking_details(riya_ctx):
    result = run_agent("hi", [], riya_ctx, FakeLLM([LLMError("boom: secret internals")]))
    assert result.stopped_reason == "llm_error" and result.needs_escalation
    assert "boom" not in result.answer


def test_time_limit(riya_ctx):
    llm = FakeLLM([LLMReply("never reached")])
    result = run_agent("hi", [], riya_ctx, llm, max_seconds=-1)
    assert result.stopped_reason == "timeout" and llm.calls == 0


def test_system_prompt_has_time_and_airports(riya_ctx):
    prompt = build_system_prompt(riya_ctx)
    assert "2026-01-15 10:00 UTC" in prompt
    assert "DEL = Delhi" in prompt and "BOM = Mumbai" in prompt

def test_an_empty_answer_is_retried_once_with_a_nudge_that_is_not_saved(riya_ctx):
    llm = FakeLLM([LLMReply(None), LLMReply("Here you go.")])
    result = run_agent("hi", [], riya_ctx, llm)
    assert result.answer == "Here you go." and llm.calls == 2
    assert "contained no text" in llm.seen[-1]["content"]  # the model saw the nudge on that call
    assert all("contained no text" not in m["content"] for m in result.messages)  # but it was not saved


def test_two_empty_answers_end_with_a_polite_fallback(riya_ctx):
    llm = FakeLLM([LLMReply("   ")])
    result = run_agent("hi", [], riya_ctx, llm)
    assert result.stopped_reason == "empty_answer" and llm.calls == 2