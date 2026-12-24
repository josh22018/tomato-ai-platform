"""Moves traces from the Redis stream into Postgres."""

import logging
from datetime import datetime

from redis.asyncio import Redis
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DataError, IntegrityError, InterfaceError

from shared.config import TRACE_STREAM
from shared.database import open_session
from shared.tables import Trace
from worker.streams import consume

logger = logging.getLogger("worker.traces")

BATCH_SIZE = 100
# The row itself is bad, so trying again cannot help. Any other error, such as a Postgres restart, is
# passed on to consume(), which reads the same traces again.
BAD_ROW_ERRORS = (DataError, IntegrityError, InterfaceError)


async def consume_traces(redis: Redis) -> None:
    await consume(redis, TRACE_STREAM, BATCH_SIZE, store)


async def store(traces: list[dict]) -> None:
    rows = [{**trace, "created_at": datetime.fromisoformat(trace["created_at"])} for trace in traces]
    try:
        await insert_rows(rows)
    except BAD_ROW_ERRORS as error:
        if error.connection_invalidated:
            raise
        # One bad row fails the whole batch, so insert them one by one and skip only the bad one.
        for row in rows:
            try:
                await insert_rows([row])
            except BAD_ROW_ERRORS as row_error:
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
