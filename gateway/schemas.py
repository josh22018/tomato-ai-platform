"""The request body, and how it becomes the payload we send to a provider."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from shared.redactor import redact_json_text, redact_text

# Only these fields are forwarded. An allowlist means `user`, `metadata` and unknown fields can never
# leak to a provider, and fields that Groq rejects (logprobs, logit_bias) are dropped.
FORWARDED_FIELDS = {
    "temperature",
    "top_p",
    "max_tokens",
    "max_completion_tokens",
    "stop",
    "seed",
    "presence_penalty",
    "frequency_penalty",
    "tools",
    "tool_choice",
    "parallel_tool_calls",
    "response_format",
    "reasoning_effort",
}


class Message(BaseModel):
    model_config = ConfigDict(extra="ignore")

    role: Literal["system", "developer", "user", "assistant", "tool"]
    content: str | list[dict[str, Any]] | None = None
    tool_calls: list[dict[str, Any]] | None = None
    tool_call_id: str | None = None


class PromptReference(BaseModel):
    """Our own addition to the OpenAI format: use a prompt from the registry as the system message."""

    id: str  # the prompt's name
    version: int | None = None  # the active version if omitted
    variables: dict[str, str | int | float] = {}


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    model: str = "auto"
    messages: list[Message] = Field(min_length=1)
    stream: bool | None = False
    stream_options: dict[str, Any] | None = None
    n: Literal[1] | None = None
    prompt: PromptReference | None = None
    max_tokens: int | None = Field(default=None, ge=1)
    max_completion_tokens: int | None = Field(default=None, ge=1)

    def wants_usage_chunk(self) -> bool:
        return bool((self.stream_options or {}).get("include_usage"))

    def to_provider_payload(self) -> dict:
        """The provider payload, with PII removed. Nothing downstream sees the original text."""
        body = self.model_dump(exclude_none=True)
        payload = {name: value for name, value in body.items() if name in FORWARDED_FIELDS}
        payload["messages"] = [redact_message(message) for message in body["messages"]]
        return payload


def redact_message(message: dict) -> dict:
    redacted = dict(message)
    if redacted["role"] == "developer":  # OpenAI's newer name for "system"
        redacted["role"] = "system"

    content = message.get("content")
    if isinstance(content, str):
        redacted["content"] = redact_text(content)
    elif isinstance(content, list):
        redacted["content"] = [redact_content_part(part) for part in content]

    if "tool_calls" in message:
        redacted["tool_calls"] = [redact_tool_call(call) for call in message["tool_calls"]]
    return redacted


def redact_content_part(part: dict) -> dict:
    if isinstance(part.get("text"), str):
        return {**part, "text": redact_text(part["text"])}
    return part


def redact_tool_call(tool_call: dict) -> dict:
    function = tool_call.get("function") or {}
    if not isinstance(function.get("arguments"), str):
        return tool_call
    return {**tool_call, "function": {**function, "arguments": redact_json_text(function["arguments"])}}
