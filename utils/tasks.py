"""fire_and_forget keeps a strong reference (asyncio holds tasks weakly, so a discarded task can
be collected mid-flight) and logs whatever the task raises with the caller's label."""

import asyncio
import logging
from collections.abc import Coroutine
from typing import Any

logger = logging.getLogger(__name__)

# Strong references to in-flight tasks; entries are discarded on completion.
_background_tasks: set[asyncio.Task] = set()


def _log_result(task: asyncio.Task, label: str) -> None:
    if task.cancelled():
        logger.debug("background task cancelled: %s", label)
        return
    exc = task.exception()
    if exc is not None:
        logger.warning("background task failed (%s): %s %s", label, type(exc).__name__, exc)


def fire_and_forget(coro: Coroutine[Any, Any, Any], label: str) -> asyncio.Task | None:
    """Schedule *coro* on the running loop and log whatever it raises. Returns the task, or None
    with no running loop (import time, non-async caller); the coroutine is then closed so Python
    does not warn about it never being awaited."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        coro.close()
        logger.warning("fire_and_forget(%s): no running event loop, dropped", label)
        return None

    task = loop.create_task(coro)
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    task.add_done_callback(lambda t: _log_result(t, label))
    return task
