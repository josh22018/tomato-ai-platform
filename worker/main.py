"""The worker: stores traces and runs evals. If it stops, LLM requests continue."""

import asyncio

from redis.asyncio import Redis

from shared.config import settings
from shared.redactor import configure_logging
from worker.eval_runner import run_evals
from worker.trace_consumer import consume_traces


async def main() -> None:
    configure_logging()
    # The timeout must be longer than the 2 s that consume_traces waits for new messages.
    redis = Redis.from_url(settings.redis_url, decode_responses=True, protocol=2, socket_timeout=10)
    # If either job crashes, the process exits and Docker starts it again.
    await asyncio.gather(consume_traces(redis), run_evals())


if __name__ == "__main__":
    asyncio.run(main())
