"""Calls exactly one model through the gateway. Used by evals and shadow traffic."""

import asyncio
import time
from dataclasses import dataclass

import httpx

from shared.config import settings

MAX_TRIES = 6
MAX_WAIT_SECONDS = 60


@dataclass
class Answer:
    text: str = ""
    error: str = ""
    latency_ms: float = 0.0
    cost_inr: float = 0.0


async def ask_gateway(client: httpx.AsyncClient, body: dict) -> Answer:
    headers = {
        "Authorization": f"Bearer {settings.eval_runner_api_key}",
        "X-Tomato-No-Fallback": "true",  # we must measure exactly this model
        "X-Tomato-Cache": "bypass",
    }
    answer = Answer(error="no answer")
    for _ in range(MAX_TRIES):
        started = time.monotonic()
        try:
            response = await client.post(
                f"{settings.gateway_url}/chat/completions", json=body, headers=headers
            )
        except httpx.HTTPError as error:
            answer = Answer(error=type(error).__name__)
            await asyncio.sleep(5)
            continue

        latency_ms = (time.monotonic() - started) * 1000
        if response.status_code == 200:
            text = response.json()["choices"][0]["message"].get("content") or ""
            return Answer(
                text.replace("\0", ""), "", latency_ms, float(response.headers["x-tomato-cost-inr"])
            )

        answer = Answer(error=response.json()["error"]["code"], latency_ms=latency_ms)
        is_temporary = response.status_code in (429, 503) and answer.error != "budget_exceeded"
        if not is_temporary:
            return answer
        # A rate limit says nothing about the model's quality, so wait instead of counting a wrong answer.
        await asyncio.sleep(min(float(response.headers.get("retry-after", 5)), MAX_WAIT_SECONDS))
    return answer
