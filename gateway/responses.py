"""Building OpenAI-shaped responses and server-sent events."""

import json
import time

REPLAY_CHUNK_CHARACTERS = 40


def first_choice(response: dict) -> dict:
    choices = response.get("choices") or [{}]
    return choices[0]


def text_response(text: str) -> dict:
    """A complete response made from cached text. No tokens were used."""
    message = {"role": "assistant", "content": text}
    return {
        "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }


def response_to_chunks(response: dict) -> list[dict]:
    """Turns a complete response into stream chunks, for clients that asked to stream."""
    choice = first_choice(response)
    message = choice.get("message") or {}
    text = message.get("content") or ""

    deltas = [{"role": "assistant"}]
    for start in range(0, len(text), REPLAY_CHUNK_CHARACTERS):
        deltas.append({"content": text[start : start + REPLAY_CHUNK_CHARACTERS]})
    if tool_calls := message.get("tool_calls"):
        deltas.append({"tool_calls": [{"index": i, **call} for i, call in enumerate(tool_calls)]})

    chunks = [{"choices": [{"index": 0, "delta": delta, "finish_reason": None}]} for delta in deltas]
    finish_reason = choice.get("finish_reason") or "stop"
    chunks.append({"choices": [{"index": 0, "delta": {}, "finish_reason": finish_reason}]})
    chunks.append({"choices": [], "usage": response.get("usage") or {}})
    return chunks


def add_standard_fields(body: dict, request_id: str, model: str, object_type: str) -> dict:
    created = body.get("created") or int(time.time())
    return {**body, "id": f"chatcmpl-{request_id}", "object": object_type, "created": created, "model": model}


def chunk_to_event(chunk: dict, request_id: str, model: str, client_wants_usage: bool) -> str | None:
    """Returns None for a chunk that only carries usage nobody asked for."""
    if not client_wants_usage and "usage" in chunk:
        chunk = {key: value for key, value in chunk.items() if key != "usage"}
        if not chunk.get("choices"):
            return None
    return to_event(add_standard_fields(chunk, request_id, model, "chat.completion.chunk"))


def to_event(data: dict) -> str:
    return f"data: {json.dumps(data, ensure_ascii=False)}\n\n"
