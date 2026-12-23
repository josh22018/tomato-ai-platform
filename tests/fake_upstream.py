"""A stand-in for Groq and Gemini, used by docker-compose.test.yml."""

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
        text = f"{provider} received: {body['messages'][-1]['content']}"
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

    async def events():
        for chunk in chunks:
            yield f"data: {json.dumps(chunk)}\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(events(), media_type="text/event-stream")
