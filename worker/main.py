"""The worker: traces, evals, shadow traffic and cleanup. If it stops, LLM requests continue."""

import asyncio

from redis.asyncio import Redis

from shared.config import settings
from shared.redactor import configure_logging
from worker.cleanup import delete_old_rows_daily
from worker.eval_runner import run_evals
from worker.shadow import run_shadow_jobs
from worker.trace_consumer import consume_traces


async def main() -> None:
    configure_logging()
    # The timeout must be longer than the 2 s that consume_traces waits for new messages.
    redis = Redis.from_url(settings.redis_url, decode_responses=True, protocol=2, socket_timeout=10)
    # If any job crashes, the process exits and Docker starts it again.
    await asyncio.gather(consume_traces(redis), run_shadow_jobs(redis), run_evals(), delete_old_rows_daily())


if __name__ == "__main__":
    asyncio.run(main())
