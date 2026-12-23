"""The HTTP endpoint, with scripted providers and no database."""

import asyncio
import json

import httpx
import pytest

from gateway.app import app
from gateway.auth import TeamContext, authenticate
from gateway.dispatcher import Dispatcher
from gateway.routing import RoutePolicy
from shared.pricing import DEFAULT_ROUTE_MODELS
from tests.helpers import ScriptedProvider

HELLO = {"model": "auto", "messages": [{"role": "user", "content": "hello"}]}


@pytest.fixture
def providers():
    return {"groq": ScriptedProvider("groq"), "gemini": ScriptedProvider("gemini")}


@pytest.fixture
async def client(providers):
    app.state.dispatcher = Dispatcher(providers)
    team = TeamContext(1, "test", {"default": RoutePolicy("default", "cheapest", DEFAULT_ROUTE_MODELS)})
    app.dependency_overrides[authenticate] = lambda: team
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as test_client:
        yield test_client
    app.dependency_overrides.clear()


def events(response) -> list:
    lines = [line.removeprefix("data: ") for line in response.text.splitlines() if line]
    return [line if line == "[DONE]" else json.loads(line) for line in lines]


async def test_plain_response(client):
    response = await client.post("/v1/chat/completions", json=HELLO)
    assert response.status_code == 200
    assert response.json()["object"] == "chat.completion"
    assert response.json()["choices"][0]["message"]["content"] == "hi"
    assert response.headers["x-tomato-provider"] == "groq"
    assert float(response.headers["x-tomato-overhead-ms"]) >= 0


async def test_overhead_includes_authentication(client):
    team = app.dependency_overrides[authenticate]()

    async def slow_authenticate():
        await asyncio.sleep(0.05)
        return team

    app.dependency_overrides[authenticate] = slow_authenticate
    response = await client.post("/v1/chat/completions", json=HELLO)
    assert float(response.headers["x-tomato-overhead-ms"]) >= 50


async def test_stream_hides_usage_unless_asked(client):
    result = events(await client.post("/v1/chat/completions", json={**HELLO, "stream": True}))
    assert result[-1] == "[DONE]"
    assert not any("usage" in chunk for chunk in result[:-1])

    body = {**HELLO, "stream": True, "stream_options": {"include_usage": True}}
    result = events(await client.post("/v1/chat/completions", json=body))
    assert result[-2]["usage"]["total_tokens"] == 6


@pytest.mark.parametrize("stream", [False, True])
async def test_chaos_header_uses_the_other_provider(client, stream):
    for name, other in [("groq", "gemini"), ("gemini", "groq")]:
        response = await client.post(
            "/v1/chat/completions",
            json={**HELLO, "stream": stream},
            headers={"X-Tomato-Chaos": f"fail-provider={name}"},
        )
        assert response.status_code == 200
        assert response.headers["x-tomato-provider"] == other


async def test_failure_mid_stream_sends_an_error_event(client, providers):
    providers["groq"].fail_after_chunks = 2
    result = events(await client.post("/v1/chat/completions", json={**HELLO, "stream": True}))
    assert result[-2]["error"]["code"] == "stream_interrupted"
    assert result[-1] == "[DONE]"


async def test_pii_and_user_field_never_reach_the_provider(client, providers):
    body = {**HELLO, "user": "a@b.com", "messages": [{"role": "user", "content": "I am 9876543210"}]}
    await client.post("/v1/chat/completions", json=body)
    sent = providers["groq"].payloads[0]
    assert sent["messages"][0]["content"] == "I am [PHONE]"
    assert "user" not in sent


@pytest.mark.parametrize("body", [{}, {"messages": []}, {**HELLO, "n": 2}, {"messages": "hi"}])
async def test_invalid_body_is_an_openai_shaped_400(client, body):
    response = await client.post("/v1/chat/completions", json=body)
    assert response.status_code == 400
    assert set(response.json()["error"]) == {"message", "type", "code"}
