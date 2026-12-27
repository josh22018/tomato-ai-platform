import json

from gateway.providers.base import ErrorKind, OpenAICompatibleProvider, leave_room_for_reasoning

# Groq answers 400 when the model itself wrote a broken tool call or broken JSON.
# That is not the client's fault, and another model may succeed.
MODEL_FAULT_CODES = {"tool_use_failed", "json_validate_failed"}


class GroqProvider(OpenAICompatibleProvider):
    name = "groq"

    def adapt_payload(self, payload: dict) -> dict:
        payload = {**payload, "messages": [remove_gemini_fields(m) for m in payload["messages"]]}
        payload = leave_room_for_reasoning(payload)
        # These are reasoning models. Low effort keeps latency and cost down unless the client asks.
        payload.setdefault("reasoning_effort", "low")

        # Groq does not support json_schema together with streaming or tools.
        response_format = payload.get("response_format") or {}
        if response_format.get("type") == "json_schema" and (payload.get("stream") or payload.get("tools")):
            del payload["response_format"]
            schema = json.dumps(response_format.get("json_schema", {}).get("schema", {}))
            instruction = f"Give your final answer only as JSON matching this JSON Schema: {schema}"
            payload["messages"] = [{"role": "system", "content": instruction}, *payload["messages"]]
        return payload

    def classify_error(self, status_code: int, error: dict) -> ErrorKind:
        if status_code == 400 and error.get("code") in MODEL_FAULT_CODES:
            return ErrorKind.MODEL_REJECTED
        return super().classify_error(status_code, error)


def remove_gemini_fields(message: dict) -> dict:
    """Drop Gemini's thought signatures from tool calls that Gemini made earlier in the chat."""
    if "tool_calls" not in message:
        return message
    tool_calls = [
        {key: value for key, value in call.items() if key != "extra_content"}
        for call in message["tool_calls"]
    ]
    return {**message, "tool_calls": tool_calls}
