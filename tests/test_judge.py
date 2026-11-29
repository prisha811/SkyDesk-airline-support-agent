import pytest

from app.llm import BedrockConverseLLM, LLMError, LLMReply, strip_reasoning
from evaluation.judge import build_judge_llm, judge_answer, parse_judgment
from tests.test_agent import FakeLLM
from evaluation.analyze import classify
from evaluation.judge import agreement, build_judge_llm, judge_answer, parse_judgment, summarize
from evaluation.run_eval import JUDGED, RUN

GOOD = '{"faithful": true, "correctness": 4, "reason": "ok"}'


@pytest.mark.parametrize("text", [
    GOOD, "```json\n" + GOOD + "\n```", "<thinking>hmm</thinking>" + GOOD, "Here you go: " + GOOD])
def test_good_judge_output_is_parsed(text):
    assert parse_judgment(text) == {"faithful": True, "correctness": 4, "reason": "ok"}


@pytest.mark.parametrize("text", [
    "", "no json at all", '{"faithful": "true", "correctness": 4}', '{"faithful": true, "correctness": 6}',
    '{"faithful": true, "correctness": 0}', '{"faithful": true, "correctness": true}',
    '{"faithful": true}', "{broken"])
def test_bad_judge_output_is_rejected(text):
    assert parse_judgment(text) is None


def test_the_judge_prompt_contains_everything_it_needs():
    llm = FakeLLM([LLMReply(GOOD)])
    result = judge_answer(llm, question="How much baggage?", retrieved=[{"id": "baggage#2", "text": "15 kg"}],
                          reference="[baggage#2] 15 kg", answer="15 kg [baggage#2]")
    prompt = llm.seen[-1]["content"]
    assert "How much baggage?" in prompt and "[baggage#2] 15 kg" in prompt and "15 kg [baggage#2]" in prompt
    assert result["faithful"] is True and result["correctness"] == 4


def test_judge_problems_are_reported_not_raised():
    kwargs = dict(question="q", retrieved=[], reference="r", answer="a")
    assert "error" in judge_answer(FakeLLM([LLMError("down")]), **kwargs)
    assert "error" in judge_answer(FakeLLM([LLMReply("not json")]), **kwargs)


def test_summary_counts_and_ignores_errors():
    s = summarize([{"faithful": True, "correctness": 5}, {"faithful": False, "correctness": 2}, {"error": "x"}])
    assert s["judged"] == 2 and s["errors"] == 1 and s["faithful"] == {"yes": 1, "total": 2}
    assert s["mean_correctness"] == 3.5 and s["correctness_distribution"]["5"] == 1


def test_agreement_maths():
    labels = {"a": {"faithful": True, "correctness": 5}, "b": {"faithful": False, "correctness": 2},
              "c": {"faithful": False, "correctness": 3}, "d": {"faithful": True, "correctness": 4}}
    judge = {"a": {"faithful": True, "correctness": 5}, "b": {"faithful": True, "correctness": 3},
             "c": {"faithful": False, "correctness": 3}, "d": {"faithful": True, "correctness": 2}}
    r = agreement(labels, judge)
    assert r["n"] == 4 and r["faithful_agreement"] == 0.75
    assert r["correctness_exact"] == 0.5 and r["correctness_within_1"] == 0.75
    assert r["confusion"] == {"both_true": 2, "both_false": 1,
                              "judge_true_human_false": 1, "judge_false_human_true": 0}
    assert {d["id"] for d in r["disagreements"]} == {"b", "d"}


def case(requested=(), retrieved=(), cited=()):
    return {"requested": [{"name": n, "arguments": "{}"} for n in requested],
            "retrieved": [{"id": i, "text": ""} for i in retrieved], "cited_ids": list(cited)}


def test_failure_triage_categories():
    assert classify(case(cited=["a#1"]), ["a#1"]) == "ok: cited an expected source"
    assert classify(case(), ["a#1"]) == "never searched"
    assert classify(case(requested=["search_policy_docs"], retrieved=["b#1"]), ["a#1"]) == \
        "searched, but the expected chunk was not retrieved"
    assert classify(case(requested=["search_policy_docs"], retrieved=["a#1"]), ["a#1"]) == \
        "retrieved the expected chunk but did not cite it"


def test_the_judge_can_be_a_different_model(monkeypatch):
    monkeypatch.setenv("JUDGE_MODEL", "some-model")
    monkeypatch.setenv("JUDGE_PROVIDER", "bedrock")
    monkeypatch.setenv("AWS_REGION", "eu-north-1")
    llm, description = build_judge_llm()
    assert isinstance(llm, BedrockConverseLLM)
    assert description["independent"] is True and description["model"] == "some-model"


def test_response_wrapper_tags_are_removed():
    assert strip_reasoning("<response>You can fly.</response>") == "You can fly."

def test_triage_separates_a_failed_search_from_a_search_that_missed():
    failed_search = case(requested=["search_policy_docs"])
    failed_search["tool_calls"] = [{"name": "search_policy_docs", "ok": False, "error_code": "TOOL_FAILURE"}]
    assert classify(failed_search, ["a#1"]) == "searched, but the search tool returned an error"


def test_only_real_result_files_are_picked_up():
    assert RUN.match("eval_20261126_004521")
    for name in ("eval_20261126_004521_judged", "eval_20261126_004521_judged_hand_labels",
                 "eval_20261126_004521_judged_agreement"):
        assert not RUN.match(name)
    assert JUDGED.match("eval_20261126_004521_judged")
    assert not JUDGED.match("eval_20261126_004521_judged_hand_labels")