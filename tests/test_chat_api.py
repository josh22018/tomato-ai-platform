"""The HTTP endpoint, with scripted providers and no database."""

import asyncio
import json

import httpx
import pytest

from gateway.app import app
from gateway.auth import authenticate
from gateway.background import wait_for_background_work
from gateway.dispatcher import Dispatcher
from gateway.limits import ALL_EVAL_TEAMS
from gateway.providers.base import ErrorKind
from gateway.routing import RoutePolicy
from shared.pricing import DEFAULT_ROUTE_MODELS
from shared.tables import PromptVersion
from tests.helpers import FakeCache, FakeLimiter, ScriptedProvider, error, make_team

HELLO = {"model": "auto", "messages": [{"role": "user", "content": "hello"}]}


class FakeTraces:
    dropped = 0

    def __init__(self):
        self.sent = []
        self.shadow_jobs = []

    def send(self, trace):
        self.sent.append(trace)

    def send_shadow_job(self, job):
        self.shadow_jobs.append(job)


class FakePrompts:
    async def get(self, name, version):
        return PromptVersion(version=version or 3, template="You help {{ company }}.")


@pytest.fixture
def providers():
    return {"groq": ScriptedProvider("groq"), "gemini": ScriptedProvider("gemini")}


@pytest.fixture
async def client(providers):
    app.state.dispatcher = Dispatcher(providers)
    app.state.limiter = FakeLimiter()
    app.state.cache = FakeCache()
    app.state.traces = FakeTraces()
    app.state.prompts = FakePrompts()
    app.dependency_overrides[authenticate] = lambda: make_team()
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
    headers = {"X-Tomato-Cache": "bypass"}
    result = events(await client.post("/v1/chat/completions", json=body, headers=headers))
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


async def test_blocked_topic_is_a_400_and_costs_nothing(client, providers):
    app.dependency_overrides[authenticate] = lambda: make_team(blocked_topics=["horoscope"])
    body = {"messages": [{"role": "user", "content": "Read my Horoscope!"}]}
    response = await client.post("/v1/chat/completions", json=body)
    assert (response.status_code, response.json()["error"]["code"]) == (400, "blocked_topic")
    assert providers["groq"].calls == []


# --- budget settlement ---


@pytest.mark.parametrize("stream", [False, True])
async def test_reported_usage_is_settled(client, stream):
    await client.post("/v1/chat/completions", json={**HELLO, "stream": stream})
    await wait_for_background_work()
    [(cost, tokens)] = app.state.limiter.settled
    assert cost > 0
    assert tokens == 6


async def test_failed_request_gives_the_reservation_back(client, providers):
    providers["groq"].errors = [error(ErrorKind.MISCONFIGURED)]
    providers["gemini"].errors = [error(ErrorKind.MISCONFIGURED)]
    response = await client.post("/v1/chat/completions", json=HELLO)
    await wait_for_background_work()
    assert response.status_code == 503
    assert app.state.limiter.settled == [(0.0, 0)]


async def test_eval_teams_also_share_one_budget(client):
    app.dependency_overrides[authenticate] = lambda: make_team(is_eval=True)
    assert (await client.post("/v1/chat/completions", json=HELLO)).status_code == 200
    await wait_for_background_work()
    assert len(app.state.limiter.settled) == 2  # its own budget and the shared one

    app.state.limiter = FakeLimiter()
    app.state.limiter.empty_budgets = [ALL_EVAL_TEAMS]
    assert (await client.post("/v1/chat/completions", json=HELLO)).status_code == 429
    await wait_for_background_work()
    assert app.state.limiter.settled == [(0.0, 0)]  # its own reservation was given back

    app.dependency_overrides[authenticate] = lambda: make_team()
    assert (await client.post("/v1/chat/completions", json=HELLO)).status_code == 200


# --- cache ---


@pytest.mark.parametrize("first_stream, second_stream", [(False, True), (True, False)])
async def test_cache_hit_works_across_stream_and_plain(client, providers, first_stream, second_stream):
    first = await client.post("/v1/chat/completions", json={**HELLO, "stream": first_stream})
    await wait_for_background_work()
    second = await client.post("/v1/chat/completions", json={**HELLO, "stream": second_stream})
    await wait_for_background_work()

    assert (first.headers["x-tomato-cache"], second.headers["x-tomato-cache"]) == ("miss", "hit")
    assert len(providers["groq"].calls) == 1
    assert app.state.limiter.settled[1] == (0.0, 0)
    if second_stream:
        result = events(second)
        assert "".join(c["choices"][0]["delta"].get("content", "") for c in result[:-1]) == "hi"
        assert result[-1] == "[DONE]"
    else:
        assert second.json()["choices"][0]["message"]["content"] == "hi"


@pytest.mark.parametrize("header", [{"X-Tomato-Chaos": "fail-provider=gemini"}, {"X-Tomato-Cache": "bypass"}])
async def test_chaos_and_bypass_skip_the_cache(client, providers, header):
    for _ in range(2):
        response = await client.post("/v1/chat/completions", json=HELLO, headers=header)
        await wait_for_background_work()
        assert response.headers["x-tomato-cache"] == "skip"
    assert len(providers["groq"].calls) == 2


async def test_interrupted_stream_is_not_cached(client, providers):
    providers["groq"].fail_after_chunks = 2
    await client.post("/v1/chat/completions", json={**HELLO, "stream": True})
    await wait_for_background_work()
    assert app.state.cache.entries == {}


# --- JSON schema ---

CITY_SCHEMA = {
    "type": "object",
    "properties": {"city": {"type": "string"}},
    "required": ["city"],
    "additionalProperties": False,
}
CITY_REQUEST = {
    **HELLO,
    "response_format": {"type": "json_schema", "json_schema": {"name": "city", "schema": CITY_SCHEMA}},
}


async def test_broken_json_is_repaired_once_and_both_calls_are_charged(client, providers):
    providers["groq"].answers = ["Sure! Paris", '{"city": "Paris"}']
    response = await client.post("/v1/chat/completions", json=CITY_REQUEST)
    await wait_for_background_work()

    assert json.loads(response.json()["choices"][0]["message"]["content"]) == {"city": "Paris"}
    repair_messages = providers["groq"].payloads[1]["messages"]
    assert repair_messages[-2]["content"] == "Sure! Paris"
    assert "not valid JSON" in repair_messages[-1]["content"]
    assert app.state.limiter.settled[0][1] == 12


async def test_json_that_stays_wrong_is_a_502_after_two_calls(client, providers):
    providers["groq"].answers = ['{"city": 1}', '{"town": "Paris"}', '{"city": "too late"}']
    response = await client.post("/v1/chat/completions", json=CITY_REQUEST)
    await wait_for_background_work()
    assert (response.status_code, response.json()["error"]["code"]) == (502, "schema_validation_failed")
    assert len(providers["groq"].calls) == 2
    assert app.state.limiter.settled[0][1] == 12
    assert app.state.cache.entries == {}


async def test_schema_with_stream_replays_the_checked_answer(client, providers):
    providers["groq"].answers = ["nope", '{"city": "Paris"}']
    result = events(await client.post("/v1/chat/completions", json={**CITY_REQUEST, "stream": True}))
    text = "".join(chunk["choices"][0]["delta"].get("content", "") for chunk in result[:-1])
    assert json.loads(text) == {"city": "Paris"}


# --- traces and prompts ---


async def only_trace() -> dict:
    await wait_for_background_work()
    [trace] = app.state.traces.sent
    return trace


async def test_trace_shows_the_fallback_chain_and_no_pii(client):
    await client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "I am 9876543210"}], "stream": True},
        headers={"X-Tomato-Chaos": "fail-provider=groq"},
    )
    trace = await only_trace()
    assert [(a["provider"], a["outcome"]) for a in trace["attempts"]] == [("groq", "chaos"), ("gemini", "ok")]
    assert (trace["status_code"], trace["provider"], trace["preview"]) == (200, "gemini", "I am [PHONE]")
    assert trace["cost_inr"] > 0
    assert trace["latency_ms"] >= trace["first_token_ms"] >= 0


async def test_refused_and_interrupted_requests_are_traced(client, providers):
    app.dependency_overrides[authenticate] = lambda: make_team(blocked_topics=["hello"])
    await client.post("/v1/chat/completions", json=HELLO)
    trace = await only_trace()
    assert (trace["status_code"], trace["status"], trace["attempts"]) == (400, "blocked_topic", [])

    app.state.traces.sent.clear()
    app.dependency_overrides[authenticate] = lambda: make_team()
    providers["groq"].fail_after_chunks = 2
    await client.post("/v1/chat/completions", json={**HELLO, "stream": True})
    trace = await only_trace()
    assert (trace["status_code"], trace["status"]) == (502, "stream_interrupted")


async def test_registry_prompt_becomes_the_system_message(client, providers):
    prompt = {"id": "greeter", "variables": {"company": "Tomato"}}
    await client.post("/v1/chat/completions", json={**HELLO, "prompt": prompt})
    sent = providers["groq"].payloads[0]
    assert sent["messages"][0] == {"role": "system", "content": "You help Tomato."}
    assert "prompt" not in sent
    assert (await only_trace())["prompt"] == "greeter v3"


async def test_missing_prompt_variable_is_a_400(client):
    response = await client.post("/v1/chat/completions", json={**HELLO, "prompt": {"id": "greeter"}})
    assert response.status_code == 400
    assert "company" in response.json()["error"]["message"]


async def test_no_fallback_header_uses_only_the_named_model(client, providers):
    providers["groq"].errors = [error(ErrorKind.MISCONFIGURED)]
    response = await client.post(
        "/v1/chat/completions",
        json={**HELLO, "model": "openai/gpt-oss-20b"},
        headers={"X-Tomato-No-Fallback": "true"},
    )
    assert response.status_code == 503
    assert providers["gemini"].calls == []


# --- shadow traffic ---


def shadow_team(percent: int):
    policy = RoutePolicy("default", "cheapest", DEFAULT_ROUTE_MODELS, "gemini-3.8-flash", percent)
    return lambda: make_team(routes={"default": policy})


@pytest.mark.parametrize("stream", [False, True])
async def test_shadow_job_is_a_redacted_copy(client, stream):
    app.dependency_overrides[authenticate] = shadow_team(100)
    body = {"messages": [{"role": "user", "content": "I am 9876543210"}], "stream": stream}
    await client.post("/v1/chat/completions", json=body)
    await wait_for_background_work()
    [job] = app.state.traces.shadow_jobs
    assert job["payload"]["messages"][0]["content"] == "I am [PHONE]"
    assert (job["live_model"], job["live_answer"]) == ("openai/gpt-oss-20b", "hi")
    assert job["shadow_model"] == "gemini-3.8-flash"


async def test_no_shadow_for_zero_percent_cache_hits_tools_or_errors(client, providers):
    app.dependency_overrides[authenticate] = shadow_team(0)
    await client.post("/v1/chat/completions", json=HELLO)
    await wait_for_background_work()

    app.dependency_overrides[authenticate] = shadow_team(100)
    assert (await client.post("/v1/chat/completions", json=HELLO)).headers["x-tomato-cache"] == "hit"
    tool = {"type": "function", "function": {"name": "f", "parameters": {}}}
    await client.post("/v1/chat/completions", json={**HELLO, "tools": [tool]})
    providers["groq"].errors = [error(ErrorKind.BAD_REQUEST)]
    providers["gemini"].errors = [error(ErrorKind.BAD_REQUEST)]
    await client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "x"}]})
    await wait_for_background_work()
    assert app.state.traces.shadow_jobs == []
