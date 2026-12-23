"""The agent: ask the model, run the tools it wants, repeat until it answers."""

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from openai import AsyncOpenAI

from agent.refunds import TOOL_DESCRIPTIONS, TOOLS

MAX_STEPS = 6


@dataclass
class AgentReply:
    text: str = ""
    tool_calls: list[dict] = field(default_factory=list)
    request_ids: list[str] = field(default_factory=list)  # one gateway trace per model call


async def run_agent(
    client: AsyncOpenAI, conversation: list[dict], tools: dict[str, Callable[..., Awaitable[dict]]] = TOOLS
) -> AgentReply:
    reply = AgentReply()
    messages = list(conversation)
    for _ in range(MAX_STEPS):
        raw = await client.chat.completions.with_raw_response.create(
            model="auto",
            messages=messages,
            tools=TOOL_DESCRIPTIONS,
            temperature=0,
            extra_body={"prompt": {"id": "refund-agent"}},  # the active version in our prompt registry
        )
        reply.request_ids.append(raw.headers.get("x-tomato-request-id", ""))
        message = raw.parse().choices[0].message
        if not message.tool_calls:
            reply.text = message.content or "Sorry, I could not find an answer."
            return reply

        messages.append(message.model_dump(exclude_none=True))
        for call in message.tool_calls:
            result = await run_tool(tools, call.function.name, call.function.arguments)
            reply.tool_calls.append(
                {"name": call.function.name, "arguments": call.function.arguments, "result": result}
            )
            messages.append({"role": "tool", "tool_call_id": call.id, "content": json.dumps(result)})

    reply.text = "Sorry, this is taking too long. A person from our team will help you."
    return reply


async def run_tool(tools: dict, name: str, arguments: str) -> dict:
    """A mistake by the model becomes an error message that it can read and correct."""
    if name not in tools:
        return {"error": f"There is no tool named {name}."}
    try:
        parsed = {key: str(value) for key, value in json.loads(arguments).items()}
        return await tools[name](**parsed)
    except (json.JSONDecodeError, AttributeError, TypeError) as error:
        return {"error": f"Invalid arguments: {error}"}
