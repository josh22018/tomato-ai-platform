from gateway.providers.base import ErrorKind, OpenAICompatibleProvider, leave_room_for_reasoning

# Gemini 3 expects the thought signature it attached to each tool call to be sent back. A tool call made
# by Groq has none, so we send a placeholder. Google documents this value, but not where it goes in the
# OpenAI format. UNVERIFIED: must be checked with a real key. If Gemini refuses it, we fall back to Groq.
PLACEHOLDER_SIGNATURE = {"google": {"thought_signature": "skip_thought_signature_validator"}}


class GeminiProvider(OpenAICompatibleProvider):
    name = "gemini"

    def adapt_payload(self, payload: dict) -> dict:
        payload = {**payload, "messages": [add_missing_signatures(m) for m in payload["messages"]]}
        # Gemini 3 always reasons. Low effort keeps latency and cost down unless the client asks.
        if payload["model"].startswith("gemini-3"):
            payload = leave_room_for_reasoning(payload)
            payload.setdefault("reasoning_effort", "low")
        return payload

    def classify_error(self, status_code: int, error: dict) -> ErrorKind:
        # Gemini reports a wrong API key as 400, which would otherwise look like the client's mistake.
        if status_code == 400 and "api key" in str(error.get("message", "")).lower():
            return ErrorKind.MISCONFIGURED
        return super().classify_error(status_code, error)


def add_missing_signatures(message: dict) -> dict:
    if "tool_calls" not in message:
        return message
    tool_calls = [{"extra_content": PLACEHOLDER_SIGNATURE, **call} for call in message["tool_calls"]]
    return {**message, "tool_calls": tool_calls}
