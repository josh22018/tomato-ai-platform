"""A stand-in for Groq and Gemini, used by docker-compose.test.yml."""

import asyncio
import json

from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

app = FastAPI()
USAGE = {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15}


@app.post("/{provider}/chat/completions")
async def chat(provider: str, request: Request):
    body = await request.json()
    wants_tool = bool(body.get("tools")) and body["messages"][-1]["role"] != "tool"
    if wants_tool:
        name = body["tools"][0]["function"]["name"]
        call = {"id": "call_1", "type": "function", "function": {"name": name, "arguments": "{}"}}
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

    if wants_tool:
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
