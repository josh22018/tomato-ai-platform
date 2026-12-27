"""The adapters, against a fake HTTP transport."""

import json

import httpx
import pytest

from gateway.providers.base import ErrorKind, ProviderError
from gateway.providers.gemini import GeminiProvider
from gateway.providers.groq import GroqProvider

PAYLOAD = {"messages": [{"role": "user", "content": "hi"}]}


def provider(provider_class, handler):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return provider_class("https://upstream.test/v1/", "secret", client)


@pytest.mark.parametrize(
    "provider_class, status, body, kind",
    [
        (GroqProvider, 429, {}, ErrorKind.RATE_LIMITED),
        (GroqProvider, 503, {}, ErrorKind.UNAVAILABLE),
        (GroqProvider, 401, {}, ErrorKind.MISCONFIGURED),
        (GeminiProvider, 402, [{"error": {"message": "No credit."}}], ErrorKind.MISCONFIGURED),
        (GroqProvider, 404, {}, ErrorKind.MODEL_REJECTED),
        (GeminiProvider, 403, {}, ErrorKind.MODEL_REJECTED),
        (GroqProvider, 400, {"error": {"message": "bad"}}, ErrorKind.BAD_REQUEST),
        (GroqProvider, 400, {"error": {"code": "tool_use_failed"}}, ErrorKind.MODEL_REJECTED),
        (GeminiProvider, 400, [{"error": {"message": "API key not valid."}}], ErrorKind.MISCONFIGURED),
    ],
)
async def test_error_classification(provider_class, status, body, kind):
    def handler(request):
        return httpx.Response(status, json=body, headers={"retry-after": "7"})

    with pytest.raises(ProviderError) as raised:
        await provider(provider_class, handler).complete(PAYLOAD, "m")
    assert (raised.value.kind, raised.value.retry_after) == (kind, 7.0)


async def test_connection_problems():
    def timeout(request):
        raise httpx.ReadTimeout("slow")

    def refused(request):
        raise httpx.ConnectError("refused")

    for handler, kind in [(timeout, ErrorKind.TIMEOUT), (refused, ErrorKind.UNAVAILABLE)]:
        with pytest.raises(ProviderError) as raised:
            await provider(GroqProvider, handler).complete(PAYLOAD, "m")
        assert raised.value.kind == kind


async def test_stream_asks_for_usage_and_detects_an_early_close():
    sent = {}

    def handler(request):
        sent.update(json.loads(request.content))
        return httpx.Response(200, text='data: {"choices": [{"delta": {"content": "x"}}]}\n\n')

    with pytest.raises(ProviderError):
        async for _ in provider(GroqProvider, handler).stream(PAYLOAD, "m"):
            pass
    assert sent["stream_options"] == {"include_usage": True}


def test_tool_history_is_adapted_when_switching_provider():
    call = {"id": "1", "type": "function", "function": {"name": "f", "arguments": "{}"}}
    signed = {**call, "extra_content": {"google": {"thought_signature": "real"}}}
    groq, gemini = provider(GroqProvider, None), provider(GeminiProvider, None)

    def adapted(target, tool_call):
        payload = {
            "model": "gemini-3.8-flash",
            "messages": [{"role": "assistant", "tool_calls": [tool_call]}],
        }
        return target.adapt_payload(payload)["messages"][0]["tool_calls"][0]

    assert adapted(groq, signed) == call
    assert adapted(gemini, signed) == signed
    assert "extra_content" in adapted(gemini, call)


def test_groq_moves_the_schema_into_the_prompt_when_streaming():
    schema_format = {"type": "json_schema", "json_schema": {"schema": {"type": "object"}}}
    groq = provider(GroqProvider, None)
    assert "response_format" in groq.adapt_payload({**PAYLOAD, "response_format": schema_format})
    streaming = groq.adapt_payload({**PAYLOAD, "response_format": schema_format, "stream": True})
    assert "response_format" not in streaming
    assert '{"type": "object"}' in streaming["messages"][0]["content"]


def test_small_limits_leave_room_for_reasoning():
    groq = GroqProvider("", "", None)
    assert groq.adapt_payload({**PAYLOAD, "model": "m", "max_tokens": 5})["max_tokens"] == 200
    assert groq.adapt_payload({**PAYLOAD, "model": "m", "max_tokens": 900})["max_tokens"] == 900
    assert "max_tokens" not in groq.adapt_payload({**PAYLOAD, "model": "m"})
