"""The only file that talks to an LLM. Two providers behind one tiny interface:
    chat(messages, tools) -> LLMReply
  - openai_compat: Groq, Ollama and others that speak the OpenAI format
  - bedrock:       AWS Bedrock through the Converse API
Choose with the LLM_PROVIDER environment variable."""
import json
import os
from pyexpat.errors import messages
import re
from dataclasses import dataclass, field

import boto3
import openai
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from dotenv import load_dotenv

load_dotenv()

class LLMError(Exception):
    """The LLM could not be reached or returned an error."""


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str  # JSON text, exactly as the model wrote it (UNTRUSTED)


@dataclass
class LLMReply:
    content: str | None
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: dict | None = None  # {"input_tokens": int, "output_tokens": int} when reported


# ---------------------------------------------------------------- OpenAI-compatible (Groq, Ollama)

class OpenAICompatLLM:
    def __init__(self, base_url: str, api_key: str, model: str,
                 timeout: float = 120.0, max_retries: int = 2):
        self.model = model
        # timeout: give up on a hung call. max_retries: the library retries connection
        # errors, rate limits and server errors a bounded number of times.
        self.client = openai.OpenAI(
            base_url=base_url, api_key=api_key, timeout=timeout, max_retries=max_retries
        )

    def chat(self, messages: list[dict], tools: list[dict] | None = None) -> LLMReply:
        kwargs = {"tools": tools} if tools else {}  # some APIs reject an empty tool list
        try:
            resp = self.client.chat.completions.create(
                model=self.model, messages=messages, temperature=0, **kwargs
            )
        except openai.OpenAIError as exc:
            raise LLMError(str(exc)) from exc
        msg = resp.choices[0].message
        calls = [ToolCall(c.id, c.function.name, c.function.arguments) for c in (msg.tool_calls or [])]
        usage = None
        if resp.usage:
            usage = {"input_tokens": resp.usage.prompt_tokens, "output_tokens": resp.usage.completion_tokens}
        return LLMReply(content=msg.content, tool_calls=calls, usage=usage)


# ---------------------------------------------------------------- AWS Bedrock (Converse API)

def to_converse(messages: list[dict]) -> tuple[list[dict], list[dict]]:
    """Translate our OpenAI-style messages into Converse's (system, messages).
    Converse rules: the system prompt is separate; roles must alternate; the first message must be
    from the user; tool requests are 'toolUse' blocks; tool results are 'toolResult' blocks inside
    a USER message (all results for one assistant turn go in the same message)."""
    system: list[dict] = []
    converted: list[dict] = []

    def add(role: str, blocks: list[dict]) -> None:
        if not blocks:
            return
        if converted and converted[-1]["role"] == role:
            converted[-1]["content"].extend(blocks)  # merge consecutive same-role messages
        else:
            converted.append({"role": role, "content": list(blocks)})

    for m in messages:
        role = m["role"]
        if role == "system":
            if not converted:
                system.append({"text": m["content"]})  # the real system prompt
            else:
                add("user", [{"text": m["content"]}])  # an app notice in the middle of the chat
        elif role == "user":
            add("user", [{"text": m["content"]}])
        elif role == "assistant":
            blocks: list[dict] = []
            if m.get("content"):  # Converse rejects empty text blocks
                blocks.append({"text": m["content"]})
            for call in m.get("tool_calls") or []:
                try:
                    arguments = json.loads(call["function"]["arguments"] or "{}")
                except json.JSONDecodeError:
                    arguments = {}
                if not isinstance(arguments, dict):
                    arguments = {}
                blocks.append({"toolUse": {"toolUseId": call["id"],
                                           "name": call["function"]["name"], "input": arguments}})
            add("assistant", blocks)
        elif role == "tool":
            try:
                payload = json.loads(m["content"])
            except json.JSONDecodeError:
                payload = {"text": m["content"]}
            if not isinstance(payload, dict):
                payload = {"value": payload}
            add("user", [{"toolResult": {"toolUseId": m["tool_call_id"],
                                         "content": [{"json": payload}]}}])

    while converted and converted[0]["role"] != "user":  # a conversation must start with the user
        converted.pop(0)
    return system, converted


def tools_to_converse(tools: list[dict]) -> dict:
    return {"tools": [
        {"toolSpec": {"name": t["function"]["name"],
                      "description": t["function"]["description"],
                      "inputSchema": {"json": t["function"]["parameters"]}}}
        for t in tools
    ]}

def strip_reasoning(text: str) -> str:
    """Some models write private notes inside <thinking> tags and wrap answers in <response> tags.
    Users must never see the notes, and the wrapper tags are just noise."""
    text = re.sub(r"<thinking>.*?</thinking>", "", text, flags=re.DOTALL)
    text = re.sub(r"<thinking>.*", "", text, flags=re.DOTALL)  # a tag that was never closed
    text = re.sub(r"</?response>", "", text)
    return text.strip()

class BedrockConverseLLM:
    def __init__(self, region: str, model_id: str, timeout: float = 60.0, max_retries: int = 2,
                 client=None):
        self.model_id = model_id
        # Credentials come from the standard AWS chain (aws configure locally, an IAM role on EC2).
        # They are never read from this project's files.
        self.client = client or boto3.client(
            "bedrock-runtime", region_name=region,
            config=Config(connect_timeout=10, read_timeout=timeout,
                          retries={"max_attempts": max_retries + 1, "mode": "standard"}))

    def chat(self, messages: list[dict], tools: list[dict] | None = None) -> LLMReply:
        system, converted = to_converse(messages)
        request = {
            "modelId": self.model_id,
            "messages": converted,
            "inferenceConfig": {"temperature": 0, "maxTokens": 1024},
        }
        if tools:
            request["toolConfig"] = tools_to_converse(tools)
        if system:
            request["system"] = system
        try:
            resp = self.client.converse(**request)
        except (BotoCoreError, ClientError) as exc:
            raise LLMError(str(exc)) from exc

        blocks = resp["output"]["message"]["content"]
        text = strip_reasoning("".join(b["text"] for b in blocks if "text" in b)) or None
        calls = [ToolCall(b["toolUse"]["toolUseId"], b["toolUse"]["name"],
                          json.dumps(b["toolUse"]["input"]))
                 for b in blocks if "toolUse" in b]
        usage = None
        if resp.get("usage"):
            usage = {"input_tokens": resp["usage"].get("inputTokens"),
                     "output_tokens": resp["usage"].get("outputTokens")}
        return LLMReply(content=text, tool_calls=calls, usage=usage)


# ---------------------------------------------------------------- choosing a provider

def llm_from_env():
    load_dotenv()  # reads .env if present; real environment variables still win
    timeout = float(os.getenv("LLM_TIMEOUT_SECONDS", "120"))
    retries = int(os.getenv("LLM_MAX_RETRIES", "1"))
    provider = os.getenv("LLM_PROVIDER", "openai_compat").lower()

    if provider == "bedrock":
        return BedrockConverseLLM(region=os.environ["AWS_REGION"],
                                  model_id=os.environ["BEDROCK_MODEL_ID"],
                                  timeout=timeout, max_retries=retries)
    if provider == "openai_compat":
        return OpenAICompatLLM(base_url=os.environ["LLM_BASE_URL"], api_key=os.environ["LLM_API_KEY"],
                               model=os.environ["LLM_MODEL"], timeout=timeout, max_retries=retries)
    raise RuntimeError(f"Unknown LLM_PROVIDER {provider!r}. Use 'bedrock' or 'openai_compat'.")