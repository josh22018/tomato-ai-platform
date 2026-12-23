"""Contract tests against a running stack, using the real OpenAI SDK.

CONTRACT_BASE_URL=http://localhost uv run pytest tests/test_contract.py
"""

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import openai
import pytest

BASE_URL = os.environ.get("CONTRACT_BASE_URL", "").rstrip("/")
pytestmark = pytest.mark.skipif(not BASE_URL, reason="set CONTRACT_BASE_URL to run")

QUESTION = [{"role": "user", "content": "Reply with the single word: ready"}]
ORDER_TOOL = {
    "type": "function",
    "function": {
        "name": "get_order",
        "description": "Look up an order",
        "parameters": {
            "type": "object",
            "properties": {"order_id": {"type": "string"}},
            "required": ["order_id"],
        },
    },
}


def provider_names() -> list[str]:
    return httpx.get(f"{BASE_URL}/api/eval/providers").json()["providers"]


@pytest.fixture(scope="module")
def client() -> openai.OpenAI:
    response = httpx.post(f"{BASE_URL}/api/eval/team")  # the body is optional
    assert response.status_code == 200
    return openai.OpenAI(base_url=f"{BASE_URL}/v1", api_key=response.json()["api_key"], max_retries=0)


def test_create_team_with_options():
    body = {"rpm": 5, "budget_inr": 1.5, "blocked_topics": ["politics"]}
    response = httpx.post(f"{BASE_URL}/api/eval/team", json=body)
    assert list(response.json()) == ["api_key"]


def test_providers():
    assert provider_names() == ["groq", "gemini"]


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}])
def test_bad_key_is_401(headers):
    response = httpx.post(f"{BASE_URL}/v1/chat/completions", headers=headers, json={"messages": QUESTION})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_api_key"


def test_large_body_is_413(client):
    response = httpx.post(
        f"{BASE_URL}/v1/chat/completions",
        headers={"Authorization": f"Bearer {client.api_key}"},
        json={"messages": [{"role": "user", "content": "x" * 1_100_000}]},
    )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "request_too_large"


def test_plain(client):
    response = client.chat.completions.create(model="auto", messages=QUESTION)
    assert response.choices[0].message.content
    assert response.usage.total_tokens > 0


def test_raw_stream_ends_with_done(client):
    response = httpx.post(
        f"{BASE_URL}/v1/chat/completions",
        headers={"Authorization": f"Bearer {client.api_key}"},
        json={"model": "auto", "messages": QUESTION, "stream": True},
        timeout=60,
    )
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.text.rstrip().endswith("data: [DONE]")


@pytest.mark.parametrize("failed", ["groq", "gemini"])
@pytest.mark.parametrize("stream", [False, True])
def test_chaos_still_succeeds(client, failed, stream):
    raw = client.chat.completions.with_raw_response.create(
        model="auto",
        messages=QUESTION,
        stream=stream,
        extra_headers={"X-Tomato-Chaos": f"fail-provider={failed}"},
    )
    assert raw.headers["x-tomato-provider"] != failed
    if stream:
        text = "".join(chunk.choices[0].delta.content or "" for chunk in raw.parse() if chunk.choices)
        assert text


@pytest.mark.parametrize("first_provider", ["groq", "gemini"])
def test_tool_round_trip_across_providers(client, first_provider):
    """One provider makes the tool call; the other must accept that history and answer."""
    other = "gemini" if first_provider == "groq" else "groq"
    messages = [{"role": "user", "content": "Use get_order to check order ORD-1001."}]
    first = client.chat.completions.create(
        model="auto",
        messages=messages,
        tools=[ORDER_TOOL],
        extra_headers={"X-Tomato-Chaos": f"fail-provider={other}"},
    )
    call = first.choices[0].message.tool_calls[0]
    assert call.function.name == "get_order"

    messages.append(first.choices[0].message.model_dump(exclude_none=True))
    messages.append({"role": "tool", "tool_call_id": call.id, "content": '{"status": "delivered"}'})
    second = client.chat.completions.create(
        model="auto",
        messages=messages,
        tools=[ORDER_TOOL],
        extra_headers={"X-Tomato-Chaos": f"fail-provider={first_provider}"},
    )
    assert second.choices[0].message.content


def test_streamed_tool_call(client):
    stream = client.chat.completions.create(
        model="auto",
        messages=[{"role": "user", "content": "Use get_order to check order ORD-1001."}],
        tools=[ORDER_TOOL],
        stream=True,
    )
    calls = [call for chunk in stream for choice in chunk.choices for call in choice.delta.tool_calls or []]
    assert calls[0].function.name == "get_order"


def create_key(**options) -> str:
    return httpx.post(f"{BASE_URL}/api/eval/team", json=options).json()["api_key"]


def ask(key: str, question: str, **options) -> httpx.Response:
    body = {"model": "auto", "messages": [{"role": "user", "content": question}], **options}
    headers = {"Authorization": f"Bearer {key}"}
    return httpx.post(f"{BASE_URL}/v1/chat/completions", headers=headers, json=body, timeout=60)


def test_rpm_limit_holds_under_concurrency():
    key = create_key(rpm=3)
    with ThreadPoolExecutor(20) as pool:
        responses = list(pool.map(lambda _: ask(key, "Say ok"), range(20)))
    refused = [response for response in responses if response.status_code == 429]
    assert len(refused) == 17
    assert all(1 <= int(response.headers["retry-after"]) <= 60 for response in refused)
    assert refused[0].json()["error"]["code"] == "rate_limit_exceeded"


def test_used_up_budget_is_429():
    response = ask(create_key(budget_inr=0), "Say ok")
    assert (response.status_code, response.json()["error"]["code"]) == (429, "budget_exceeded")
    assert int(response.headers["retry-after"]) > 0


def test_blocked_topic_is_400():
    key = create_key(blocked_topics=["politics"])
    response = ask(key, "What do you think about politics?")
    assert (response.status_code, response.json()["error"]["code"]) == (400, "blocked_topic")
    assert ask(key, "Say ok").status_code == 200


def test_json_schema_is_enforced():
    schema = {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}
    response_format = {"type": "json_schema", "json_schema": {"name": "city", "schema": schema}}
    response = ask(create_key(), "What is the capital of France?", response_format=response_format)
    assert "city" in json.loads(response.json()["choices"][0]["message"]["content"])


def test_cache_hits_only_for_the_same_team_and_meaning():
    team_a, team_b = create_key(), create_key()

    def cache_status(key: str, question: str, **options) -> str:
        return ask(key, question, **options).headers["x-tomato-cache"]

    assert cache_status(team_a, "What is the status of order 1234?") == "miss"
    time.sleep(1)  # the entry is stored after the response
    assert cache_status(team_a, "What is the status of order 1234?") == "hit"
    assert cache_status(team_a, "What's the status of order 1234?", stream=True) == "hit"
    assert cache_status(team_a, "What is the status of order 1235?") == "miss"
    assert cache_status(team_a, "What is the status of order 1234?", temperature=0.7) == "skip"
    assert cache_status(team_b, "What is the status of order 1234?") == "miss"
