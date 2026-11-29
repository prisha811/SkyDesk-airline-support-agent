import json

import pytest
from botocore.exceptions import ClientError

from app.llm import BedrockConverseLLM, LLMError, llm_from_env, to_converse, tools_to_converse, strip_reasoning
from app.tools.registry import tool_definitions


class FakeClient:
    """Stands in for boto3's bedrock-runtime client."""

    def __init__(self, response=None, error=None):
        self.response, self.error, self.request = response, error, None

    def converse(self, **request):
        self.request = request
        if self.error:
            raise self.error
        return self.response


def model_reply(*blocks):
    return {"output": {"message": {"role": "assistant", "content": list(blocks)}},
            "usage": {"inputTokens": 11, "outputTokens": 5}}


def test_system_prompt_is_separated_and_app_notices_become_user_text():
    messages = [{"role": "system", "content": "RULES"},
                {"role": "user", "content": "hi"},
                {"role": "assistant", "content": "hello"},
                {"role": "system", "content": "[App notice] done"},
                {"role": "user", "content": "thanks"}]
    system, converted = to_converse(messages)
    assert system == [{"text": "RULES"}]
    assert [m["role"] for m in converted] == ["user", "assistant", "user"]
    assert [b["text"] for b in converted[2]["content"]] == ["[App notice] done", "thanks"]


def test_tool_calls_and_results_use_converse_blocks():
    messages = [
        {"role": "system", "content": "R"},
        {"role": "user", "content": "flights"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "a", "type": "function", "function": {"name": "search_flights", "arguments": '{"origin": "DEL"}'}},
            {"id": "b", "type": "function", "function": {"name": "get_user_bookings", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "a", "content": json.dumps({"ok": True, "data": {"count": 0}})},
        {"role": "tool", "tool_call_id": "b", "content": json.dumps({"ok": True, "data": {"count": 2}})},
    ]
    _, converted = to_converse(messages)
    assert [m["role"] for m in converted] == ["user", "assistant", "user"]
    assistant = converted[1]["content"]
    assert all("text" not in b for b in assistant)  # the empty text is left out
    assert assistant[0]["toolUse"] == {"toolUseId": "a", "name": "search_flights", "input": {"origin": "DEL"}}
    results = converted[2]["content"]
    assert [r["toolResult"]["toolUseId"] for r in results] == ["a", "b"]  # both in ONE user message
    assert results[0]["toolResult"]["content"] == [{"json": {"ok": True, "data": {"count": 0}}}]


def test_conversation_always_starts_with_a_user_message():
    messages = [{"role": "system", "content": "R"}, {"role": "assistant", "content": "old"},
                {"role": "user", "content": "hi"}]
    _, converted = to_converse(messages)
    assert [m["role"] for m in converted] == ["user"]


def test_unreadable_tool_arguments_become_an_empty_object():
    messages = [{"role": "user", "content": "x"},
                {"role": "assistant", "content": "", "tool_calls": [
                    {"id": "a", "type": "function", "function": {"name": "t", "arguments": "{broken"}}]}]
    _, converted = to_converse(messages)
    assert converted[1]["content"][0]["toolUse"]["input"] == {}


def test_every_tool_converts_and_none_exposes_a_user_id():
    config = tools_to_converse(tool_definitions())
    assert len(config["tools"]) == len(tool_definitions())
    for tool in config["tools"]:
        schema = tool["toolSpec"]["inputSchema"]["json"]
        assert schema["type"] == "object" and "user_id" not in schema.get("properties", {})


def test_chat_returns_text_and_token_usage():
    client = FakeClient(model_reply({"text": "Hello!"}))
    llm = BedrockConverseLLM("eu-north-1", "some-model", client=client)
    reply = llm.chat([{"role": "system", "content": "R"}, {"role": "user", "content": "hi"}],
                     tool_definitions())
    assert reply.content == "Hello!" and reply.tool_calls == []
    assert reply.usage == {"input_tokens": 11, "output_tokens": 5}
    assert client.request["modelId"] == "some-model" and client.request["system"] == [{"text": "R"}]
    assert client.request["inferenceConfig"]["temperature"] == 0 and "toolConfig" in client.request


def test_chat_turns_a_tool_use_block_into_a_tool_call():
    client = FakeClient(model_reply({"toolUse": {"toolUseId": "t1", "name": "get_user_bookings", "input": {}}}))
    reply = BedrockConverseLLM("eu-north-1", "m", client=client).chat(
        [{"role": "user", "content": "my bookings"}], tool_definitions())
    assert reply.content is None
    assert [(c.id, c.name, c.arguments) for c in reply.tool_calls] == [("t1", "get_user_bookings", "{}")]


def test_aws_errors_become_llm_errors():
    error = ClientError({"Error": {"Code": "ThrottlingException", "Message": "slow down"}}, "Converse")
    llm = BedrockConverseLLM("eu-north-1", "m", client=FakeClient(error=error))
    with pytest.raises(LLMError):
        llm.chat([{"role": "user", "content": "hi"}], tool_definitions())


def test_provider_switch(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "bedrock")
    monkeypatch.setenv("AWS_REGION", "eu-north-1")
    monkeypatch.setenv("BEDROCK_MODEL_ID", "amazon.nova-lite-v1:0")
    assert isinstance(llm_from_env(), BedrockConverseLLM)
    monkeypatch.setenv("LLM_PROVIDER", "nonsense")
    with pytest.raises(RuntimeError):
        llm_from_env()

@pytest.mark.parametrize("raw, expected", [
    ("<thinking>my plan</thinking>\nHello!", "Hello!"),
    ("<thinking>line one\nline two</thinking>", ""),
    ("Hi <thinking>never closed", "Hi"),
    ("No tags here.", "No tags here."),
])
def test_private_reasoning_is_removed(raw, expected):
    assert strip_reasoning(raw) == expected


def test_a_thinking_only_reply_becomes_empty_content():
    client = FakeClient(model_reply({"text": "<thinking>I should answer.</thinking>"}))
    reply = BedrockConverseLLM("eu-north-1", "m", client=client).chat(
        [{"role": "user", "content": "hi"}], tool_definitions())
    assert reply.content is None