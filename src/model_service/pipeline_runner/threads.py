"""Blocking calls on threads, off the replica's event loop."""

from __future__ import annotations

import asyncio
import contextvars
from functools import partial
from typing import TYPE_CHECKING, Any


if TYPE_CHECKING:
    from collections.abc import Callable
    from concurrent.futures import Executor


async def in_thread[T](
    pool: Executor | None, function: Callable[..., T], *args: Any
) -> T:
    """Call a blocking function on a pool thread and wait for it.

    The thread sees the caller's context variables, such as the execution ID
    the logs carry.

    Args:
        pool: The pool; None for the loop's default one.
        function: What to call.
        *args: Its arguments.

    Returns:
        What it returned.
    """
    call = partial(contextvars.copy_context().run, function, *args)
    return await outlast_cancellation(
        asyncio.get_running_loop().run_in_executor(pool, call)
    )


async def outlast_cancellation[T](future: asyncio.Future[T]) -> T:
    """Wait for a thread's future, however often the task is cancelled.

    A thread can't be stopped, so a cancelled caller still waits for it: what
    the thread uses is not closed or released under it.

    Args:
        future: The thread's future.

    Returns:
        Its result.

    Raises:
        CancelledError: Once the thread is done, if the task was cancelled
            while it waited.
    """
    cancelled = False
    while not future.done():
        try:
            await asyncio.shield(future)
        except asyncio.CancelledError:
            cancelled = True
    if cancelled:
        raise asyncio.CancelledError
    return future.result()
