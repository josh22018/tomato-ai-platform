"""Shadow traffic: sends copies of real requests to a candidate model. The user never waits for it."""

import httpx
from redis.asyncio import Redis
from sqlalchemy.dialects.postgresql import insert

from shared.config import SHADOW_STREAM
from shared.database import open_session
from shared.redactor import redact_text
from shared.tables import ShadowResult
from worker.gateway_client import ask_gateway
from worker.streams import consume


async def run_shadow_jobs(redis: Redis) -> None:
    async with httpx.AsyncClient(timeout=60) as client:

        async def handle(jobs: list[dict]) -> None:
            for job in jobs:
                await run_job(client, job)

        await consume(redis, SHADOW_STREAM, 1, handle)


async def run_job(client: httpx.AsyncClient, job: dict) -> None:
    payload = job.pop("payload")
    answer = await ask_gateway(client, {**payload, "model": job["shadow_model"]})
    row = {
        **job,
        "shadow_answer": redact_text(answer.text),
        "shadow_latency_ms": answer.latency_ms,
        "shadow_cost_inr": answer.cost_inr,
        "shadow_error": answer.error,
    }
    async with open_session() as session:
        await session.execute(insert(ShadowResult).values(row).on_conflict_do_nothing())
        await session.commit()
