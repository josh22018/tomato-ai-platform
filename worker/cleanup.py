"""Deletes old traces and shadow results once a day, so that the database does not grow forever."""

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete
from sqlalchemy.exc import SQLAlchemyError

from shared.database import open_session
from shared.tables import ShadowResult, Trace

logger = logging.getLogger("worker.cleanup")

# Longer than a month, because the team pages add up this month's spend from the traces.
KEEP_DAYS = 35


async def delete_old_rows_daily() -> None:
    while True:
        try:
            await delete_old_rows()
            await asyncio.sleep(24 * 3600)
        except (SQLAlchemyError, OSError) as error:
            logger.warning("will retry in 1 minute: %s", type(error).__name__)
            await asyncio.sleep(60)


async def delete_old_rows() -> None:
    oldest = datetime.now(UTC) - timedelta(days=KEEP_DAYS)
    async with open_session() as session:
        for table in (Trace, ShadowResult):
            result = await session.execute(delete(table).where(table.created_at < oldest))
            logger.info("deleted %s old rows from %s", result.rowcount, table.__tablename__)
        await session.commit()
