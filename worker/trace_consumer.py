"""Moves traces from the Redis stream into Postgres."""

import asyncio
import json
import logging
from datetime import datetime

from redis.asyncio import Redis
from redis.exceptions import RedisError, ResponseError
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from shared.config import TRACE_STREAM
from shared.database import open_session
from shared.tables import Trace

logger = logging.getLogger("worker.traces")

GROUP = "worker"
CONSUMER = "worker-1"
BATCH_SIZE = 100
UNACKNOWLEDGED = "0"  # messages this consumer received before but never finished
NEW = ">"


async def consume_traces(redis: Redis) -> None:
    read_from = UNACKNOWLEDGED
    while True:
        try:
            if read_from == UNACKNOWLEDGED:
                await create_group(redis)
            reply = await redis.xreadgroup(
                GROUP, CONSUMER, {TRACE_STREAM: read_from}, count=BATCH_SIZE, block=2000
            )
            messages = reply[0][1] if reply else []
            if messages:
                await store(messages)
                # Acknowledge only now. If we crash before this line, the messages are read again.
                await redis.xack(TRACE_STREAM, GROUP, *[message_id for message_id, _ in messages])
            else:
                read_from = NEW
        except (RedisError, SQLAlchemyError, OSError) as error:
            logger.warning("will retry in 2 s: %s", type(error).__name__)
            await asyncio.sleep(2)
            read_from = UNACKNOWLEDGED


async def create_group(redis: Redis) -> None:
    try:
        await redis.xgroup_create(TRACE_STREAM, GROUP, id="0", mkstream=True)
    except ResponseError as error:
        if "BUSYGROUP" not in str(error):  # it already exists
            raise


async def store(messages: list[tuple[str, dict]]) -> None:
    rows = [to_row(fields) for _, fields in messages if fields]
    try:
        await insert_rows(rows)
    except DBAPIError as error:
        if error.connection_invalidated or len(rows) == 0:
            raise
        # One bad row fails the whole batch, so insert them one by one and skip only the bad one.
        for row in rows:
            try:
                await insert_rows([row])
            except DBAPIError as row_error:
                if row_error.connection_invalidated:
                    raise
                logger.error("skipped trace %s: %s", row["request_id"], type(row_error.orig).__name__)


async def insert_rows(rows: list[dict]) -> None:
    if not rows:
        return
    async with open_session() as session:
        # A trace may arrive twice after a crash. The second copy is ignored.
        await session.execute(insert(Trace).values(rows).on_conflict_do_nothing())
        await session.commit()


def to_row(fields: dict) -> dict:
    row = json.loads(fields["trace"])
    row["created_at"] = datetime.fromisoformat(row["created_at"])
    return row
