# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Bounded chunk queue for streamed command execution (#23256).

Command output is content: it is never dropped. At the bound the producer
(the process-output reader) BLOCKS, which backpressures the subprocess pipe;
only the end-of-stream sentinel is admitted past the bound.
"""

import asyncio
from typing import Any, AsyncIterator

from autobot_shared.bounded_queue import BoundedEventQueue
from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

#: Output chunks buffered between a streamed command and its consumer.
CHUNK_QUEUE_MAX = env_int_clamped("AUTOBOT_EXEC_STREAM_CHUNK_QUEUE_MAX", 1000, 1, 1_000_000)


def new_chunk_queue() -> BoundedEventQueue:
    """A chunk queue whose producer blocks when full (content is never dropped)."""
    return BoundedEventQueue(CHUNK_QUEUE_MAX, name="exec chunk queue")


async def cancel_and_reap(*tasks: asyncio.Task) -> None:
    """Cancel every task in *tasks*, then wait until all have finished (#23255).

    The producer of a bounded queue parks at ``put`` once the consumer stops reading, so an abandoned
    stream must cancel and await it. All tasks are cancelled before the first await, so a second
    cancellation of the caller mid-reap cannot leave a task running. Waiting uses ``asyncio.wait`` so a
    task's own ``CancelledError`` is never raised here while the caller's own cancellation still
    propagates; any other failure of a task is logged, not dropped.
    """
    if not tasks:
        return
    for task in tasks:
        task.cancel()
    await asyncio.wait(set(tasks))
    for task in tasks:
        if not task.cancelled() and task.exception() is not None:
            logger.error("Stream task %s failed", task.get_name(), exc_info=task.exception())


async def pump_chunks(source: AsyncIterator[Any], chunk_queue: BoundedEventQueue, sentinel: object) -> None:
    """Move *source* into *chunk_queue* (blocking at the bound); the sentinel is always admitted at the end."""
    try:
        try:
            async for chunk in source:
                await chunk_queue.put(chunk)
        finally:  # #23255: ``async for`` does not close the source on cancellation; await its cleanup here
            aclose = getattr(source, "aclose", None)
            if aclose is not None:
                await aclose()
    finally:
        chunk_queue.put_overbound(sentinel)  # unconditional: a failing aclose must not block the terminal admission


def start_pump(source: AsyncIterator[Any]) -> tuple[asyncio.Task, BoundedEventQueue, object]:
    """Start moving *source* into a fresh bounded queue; returns the producer task, the queue and its sentinel."""
    sentinel = object()
    chunk_queue = new_chunk_queue()
    return asyncio.create_task(pump_chunks(source, chunk_queue, sentinel)), chunk_queue, sentinel


async def drain_until(chunk_queue: BoundedEventQueue, sentinel: object, timeout: float) -> AsyncIterator[Any]:
    """Yield queued chunks until *sentinel*; ``asyncio.TimeoutError`` once *timeout* seconds have passed.

    #7246: an async generator cannot be passed to ``asyncio.wait_for``, so the deadline is applied to each
    ``get`` of the queue instead.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        remaining = deadline - loop.time()
        if remaining <= 0:
            raise asyncio.TimeoutError()
        chunk = await asyncio.wait_for(chunk_queue.get(), timeout=remaining)
        if chunk is sentinel:
            return
        yield chunk
