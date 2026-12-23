"""Sends traces and shadow jobs to Redis streams without ever making a request wait."""

import asyncio
import json
import logging

from redis.asyncio import Redis
from redis.exceptions import RedisError

from shared.config import SHADOW_STREAM, TRACE_STREAM

logger = logging.getLogger("gateway.traces")

QUEUE_SIZE = 10_000
STREAM_MAX_LENGTH = 100_000  # if the worker is down for long, Redis drops the oldest traces


class TraceSender:
    def __init__(self, redis: Redis, queue_size: int = QUEUE_SIZE):
        self.redis = redis
        self.queue: asyncio.Queue[tuple[str, dict]] = asyncio.Queue(queue_size)
        self.dropped = 0  # shown by /healthz
        self.task: asyncio.Task | None = None

    def send(self, trace: dict) -> None:
        self._put(TRACE_STREAM, trace)

    def send_shadow_job(self, job: dict) -> None:
        self._put(SHADOW_STREAM, job)

    def _put(self, stream: str, item: dict) -> None:
        """Not async on purpose: it can never wait."""
        try:
            self.queue.put_nowait((stream, item))
        except asyncio.QueueFull:
            self.dropped += 1

    async def run(self) -> None:
        while True:
            stream, item = await self.queue.get()
            try:
                await self.redis.xadd(
                    stream, {"json": json.dumps(item)}, maxlen=STREAM_MAX_LENGTH, approximate=True
                )
            except RedisError as error:
                self.dropped += 1
                logger.warning("trace dropped (%d so far): %s", self.dropped, error)
            finally:
                self.queue.task_done()

    def start(self) -> None:
        self.task = asyncio.create_task(self.run())

    async def stop(self) -> None:
        """At shutdown, send what is still queued, but do not wait long."""
        try:
            await asyncio.wait_for(self.queue.join(), timeout=5)
        except TimeoutError:
            logger.warning("%d traces lost at shutdown", self.queue.qsize())
        self.task.cancel()
