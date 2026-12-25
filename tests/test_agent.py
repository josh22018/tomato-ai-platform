"""The agent's rules and loop, without a database or a gateway."""

import json

import httpx
import openai
import pytest

from agent import app as agent_app
from agent.loop import MAX_STEPS, AgentReply, run_agent, run_tool
from agent.refunds import check_rules
from shared.tables import AgentOrder


def order(**changes) -> AgentOrder:
    values = {"id": "ORD-1", "amount_inr": 300, "status": "delivered", "delivered_days_ago": 1}
    return AgentOrder(**{**values, **changes})


@pytest.mark.parametrize(
    "changes, already_refunded, eligible",
    [
        ({}, False, True),
        ({"delivered_days_ago": 7}, False, True),
        ({"delivered_days_ago": 8}, False, False),
        ({"status": "on_the_way", "delivered_days_ago": None}, False, False),
        ({"amount_inr": 5001}, False, False),
        ({}, True, False),
    ],
)
def test_refund_rules(changes, already_refunded, eligible):
    assert check_rules(order(**changes), already_refunded)[0] is eligible


def scripted_client(messages: list[dict], requests: list[dict]) -> openai.AsyncOpenAI:
    """An OpenAI client whose server answers with the given messages, then repeats the last one."""

    def handler(request):
        requests.append(json.loads(request.content))
        message = messages[min(len(requests), len(messages)) - 1]
        choice = {"index": 0, "message": {"role": "assistant", **message}, "finish_reason": "stop"}
        body = {"id": "x", "object": "chat.completion", "created": 1, "model": "m", "choices": [choice]}
        return httpx.Response(200, json=body, headers={"x-tomato-request-id": f"r{len(requests)}"})

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return openai.AsyncOpenAI(base_url="http://gateway.test/v1", api_key="x", http_client=http_client)


def tool_message(name: str, arguments: str) -> dict:
    function = {"name": name, "arguments": arguments}
    return {"content": None, "tool_calls": [{"id": "c1", "type": "function", "function": function}]}


async def fake_get_order(order_id: str) -> dict:
    return {"order_id": order_id, "status": "delivered"}


QUESTION = [{"role": "user", "content": "Where is ORD-1?"}]


async def test_tool_result_goes_back_to_the_model():
    requests = []
    client = scripted_client(
        [tool_message("get_order", '{"order_id": "ORD-1"}'), {"content": "Done"}], requests
    )
    reply = await run_agent(client, QUESTION, {"get_order": fake_get_order})
    assert reply.text == "Done"
    assert reply.request_ids == ["r1", "r2"]
    assert json.loads(requests[1]["messages"][-1]["content"])["status"] == "delivered"
    assert requests[0]["prompt"] == {"id": "refund-agent"}


async def test_endless_tool_calls_are_stopped():
    requests = []
    client = scripted_client([tool_message("get_order", '{"order_id": "ORD-1"}')], requests)
    reply = await run_agent(client, QUESTION, {"get_order": fake_get_order})
    assert len(requests) == MAX_STEPS
    assert "person" in reply.text


@pytest.mark.parametrize(
    "name, arguments", [("hack", "{}"), ("get_order", "{"), ("get_order", "[]"), ("get_order", "{}")]
)
async def test_model_mistakes_become_error_results(name, arguments):
    assert "error" in await run_tool({"get_order": fake_get_order}, name, arguments)


async def test_one_visitor_cannot_use_up_the_agent(monkeypatch):
    async def answer(client, conversation):
        return AgentReply(text="hi")

    monkeypatch.setattr(agent_app, "run_agent", answer)
    monkeypatch.setattr(agent_app, "MESSAGES_PER_VISITOR_PER_DAY", 2)
    agent_app.app.state.client = None
    transport = httpx.ASGITransport(agent_app.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:

        async def send(address: str) -> int:
            body = {"messages": [{"role": "user", "content": "hi"}]}
            response = await client.post("/agent/chat", json=body, headers={"X-Forwarded-For": address})
            return response.status_code

        assert [await send("1.1.1.1") for _ in range(3)] == [200, 200, 429]
        assert await send("2.2.2.2") == 200
