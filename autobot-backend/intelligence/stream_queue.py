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


async def cancel_and_reap(task: asyncio.Task) -> None:
    """Cancel *task* and wait until it has finished (#23255).

    The producer of a bounded queue parks at ``put`` once the consumer stops reading, so an abandoned
    stream must cancel and await it. Waiting uses ``asyncio.wait`` so the task's own ``CancelledError``
    is never raised here while the caller's own cancellation still propagates; any other failure of the
    task is logged, not dropped.
    """
    task.cancel()
    await asyncio.wait({task})
    if not task.cancelled() and task.exception() is not None:
        logger.error("Stream producer failed", exc_info=task.exception())


async def pump_chunks(source: AsyncIterator[Any], chunk_queue: BoundedEventQueue, sentinel: object) -> None:
    """Move *source* into *chunk_queue* (blocking at the bound); the sentinel is always admitted at the end."""
    try:
        async for chunk in source:
            await chunk_queue.put(chunk)
    finally:
        chunk_queue.put_overbound(sentinel)
