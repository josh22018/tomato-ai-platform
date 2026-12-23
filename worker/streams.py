"""Reads a Redis stream so that no message is lost, even if the worker crashes."""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable

from redis.asyncio import Redis
from redis.exceptions import RedisError, ResponseError
from sqlalchemy.exc import SQLAlchemyError

logger = logging.getLogger("worker.streams")

GROUP = "worker"
CONSUMER = "worker-1"
UNACKNOWLEDGED = "0"  # messages this consumer received before but never finished
NEW = ">"


async def consume(
    redis: Redis, stream: str, batch_size: int, handle: Callable[[list[dict]], Awaitable[None]]
) -> None:
    read_from = UNACKNOWLEDGED
    while True:
        try:
            if read_from == UNACKNOWLEDGED:
                await create_group(redis, stream)
            reply = await redis.xreadgroup(GROUP, CONSUMER, {stream: read_from}, count=batch_size, block=2000)
            messages = reply[0][1] if reply else []
            if messages:
                await handle([json.loads(fields["json"]) for _, fields in messages if fields])
                # Acknowledge only now. If we crash before this line, the messages are read again.
                await redis.xack(stream, GROUP, *[message_id for message_id, _ in messages])
            else:
                read_from = NEW
        except (RedisError, SQLAlchemyError, OSError) as error:
            logger.warning("%s: will retry in 2 s: %s", stream, type(error).__name__)
            await asyncio.sleep(2)
            read_from = UNACKNOWLEDGED


async def create_group(redis: Redis, stream: str) -> None:
    try:
        await redis.xgroup_create(stream, GROUP, id="0", mkstream=True)
    except ResponseError as error:
        if "BUSYGROUP" not in str(error):  # it already exists
            raise
