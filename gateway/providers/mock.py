"""Fixed latency and fake tokens. For the load test only; enabled by MOCK_PROVIDER_ENABLED."""

import asyncio
from collections.abc import AsyncGenerator

from gateway.providers.base import Provider

FIRST_TOKEN_SECONDS = 0.2
BETWEEN_TOKENS_SECONDS = 0.02
TOKENS = ["This ", "is ", "a ", "mock ", "answer."]
USAGE = {"prompt_tokens": 10, "completion_tokens": len(TOKENS), "total_tokens": 10 + len(TOKENS)}


class MockProvider(Provider):
    name = "mock"

    async def complete(self, payload: dict, model: str) -> dict:
        await asyncio.sleep(FIRST_TOKEN_SECONDS + BETWEEN_TOKENS_SECONDS * len(TOKENS))
        message = {"role": "assistant", "content": "".join(TOKENS)}
        return {"choices": [{"index": 0, "message": message, "finish_reason": "stop"}], "usage": USAGE}

    async def stream(self, payload: dict, model: str) -> AsyncGenerator[dict]:
        await asyncio.sleep(FIRST_TOKEN_SECONDS)
        for token in TOKENS:
            yield {"choices": [{"index": 0, "delta": {"content": token}, "finish_reason": None}]}
            await asyncio.sleep(BETWEEN_TOKENS_SECONDS)
        yield {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
        yield {"choices": [], "usage": USAGE}
