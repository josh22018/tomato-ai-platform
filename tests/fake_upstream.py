"""A stand-in for Groq and Gemini, used by docker-compose.test.yml."""

import asyncio
import json
import re

from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

app = FastAPI()
USAGE = {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15}


def next_tool_call(body: dict) -> dict | None:
    """Calls each tool once, in order, and stops when a tool says that the order is not eligible."""
    tools, last_message = body.get("tools") or [], body["messages"][-1]
    done = sum(message["role"] == "tool" for message in body["messages"])
    if done >= len(tools) or '"eligible": false' in str(last_message["content"]):
        return None
    text = " ".join(str(message.get("content")) for message in body["messages"])
    order_ids = re.findall(r"ORD-\d+", text) or ["ORD-1001"]
    arguments = {"order_id": order_ids[-1]}
    name = tools[done]["function"]["name"]
    if name == "issue_refund":
        arguments["reason"] = "test"
    return {
        "id": f"call_{done}",
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


@app.post("/{provider}/chat/completions")
async def chat(provider: str, request: Request):
    body = await request.json()
    call = next_tool_call(body)
    if call:
        output, finish_reason = {"tool_calls": [call]}, "tool_calls"
    else:
        # Echo the last message, so tests can see exactly what reached the provider.
        # A JSON request first gets a broken answer, so that the repair call is exercised too.
        is_json = (body.get("response_format") or {}).get("type") == "json_schema"
        is_repair = "That answer is invalid" in str(body["messages"][-1]["content"])
        text = f"{provider} received: {body['messages'][-1]['content']}"
        if is_json:
            text = '{"city": "Paris"}' if is_repair else "Paris, of course"
        output, finish_reason = {"content": text}, "stop"

    if not body.get("stream"):
        message = {"role": "assistant", "content": None, **output}
        choice = {"index": 0, "message": message, "finish_reason": finish_reason}
        return {"choices": [choice], "usage": USAGE}

    if call:
        output = {"tool_calls": [{"index": 0, **call}]}
    chunks = [
        {"choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": output, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": finish_reason}]},
        {"choices": [], "usage": USAGE},
    ]

    if "slowly" in str(body["messages"][-1]["content"]):
        chunks = [chunks[1]] * 50 + chunks[2:]

    async def events():
        for chunk in chunks:
            yield f"data: {json.dumps(chunk)}\n\n"
            if len(chunks) > 50:
                await asyncio.sleep(0.1)
        yield "data: [DONE]\n\n"

    return StreamingResponse(events(), media_type="text/event-stream")
