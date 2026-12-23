"""Work that happens after the response, so the client never waits for it."""

import asyncio
import logging
from collections.abc import Coroutine

logger = logging.getLogger("gateway")

_tasks: set[asyncio.Task] = set()  # asyncio may drop a running task that nothing refers to


def run_in_background(work: Coroutine) -> None:
    task = asyncio.create_task(work)
    _tasks.add(task)
    task.add_done_callback(_finished)


def _finished(task: asyncio.Task) -> None:
    _tasks.discard(task)
    if not task.cancelled() and task.exception():
        logger.error("background work failed", exc_info=task.exception())


async def wait_for_background_work() -> None:
    """Used at shutdown, so that no spending goes unrecorded."""
    if _tasks:
        await asyncio.wait(_tasks, timeout=5)
