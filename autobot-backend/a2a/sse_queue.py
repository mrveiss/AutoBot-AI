# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Bounded pub/sub -> SSE queue for A2A task streams (#23256).

Full-queue policy per event class: a non-terminal ``state_change`` is status
(the oldest is dropped, counted, at the bound); artifacts, terminal events and
unparseable payloads are content and BLOCK the pub/sub reader.

Blocking the reader stops it draining the Redis pub/sub connection, so a consumer
that stays slow lets the server's client-output-buffer limit disconnect the
subscriber. ``listen()`` then raises and :func:`enqueue_stream_failure` ends the
SSE stream with an explicit ``error`` event (the same shape the stream uses for
"Redis unavailable") instead of closing it silently with no terminal event.
"""

import json

from autobot_shared.bounded_queue import BoundedEventQueue
from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.monitoring.metrics.websocket import DROP_NS_QUEUES, DROP_REASON_A2A_STATE_DROPPED

logger = get_logger(__name__)

#: Pub/sub messages buffered per task SSE stream.
A2A_SSE_QUEUE_MAX = env_int_clamped("AUTOBOT_A2A_SSE_QUEUE_MAX", 1000, 1, 1_000_000)


def new_sse_queue() -> BoundedEventQueue:
    """The per-stream queue between the pub/sub reader and the SSE generator."""
    return BoundedEventQueue(
        A2A_SSE_QUEUE_MAX,
        drop_namespace=DROP_NS_QUEUES,
        drop_reason=DROP_REASON_A2A_STATE_DROPPED,
        name="a2a sse queue",
    )


def _data_event(data: str, task_id: str) -> tuple:
    """(event name, is_terminal) for a pub/sub payload; unparseable payloads are content."""
    try:
        parsed = json.loads(data)
        return parsed.get("event"), bool(parsed.get("terminal"))
    except Exception:
        logger.debug("Could not parse pub/sub payload for task %s", task_id)
        return None, False


async def enqueue_pubsub_data(queue: BoundedEventQueue, data: str, task_id: str) -> bool:
    """Queue one payload under the class policy above; True when it was terminal."""
    event, terminal = _data_event(data, task_id)
    if event == "state_change" and not terminal:
        queue.put_droppable(data)
        return False
    await queue.put(data)
    if terminal:
        queue.put_overbound(None)  # sentinel — stop the loop
    return terminal


#: The error event shape ``api/a2a.py`` already sends when Redis is unavailable.
STREAM_INTERRUPTED_EVENT = json.dumps({"event": "error", "message": "Event stream interrupted"})


def enqueue_stream_failure(queue: BoundedEventQueue) -> None:
    """End the stream after a pub/sub failure: an error event, then the sentinel (both admitted past the bound)."""
    queue.put_overbound(STREAM_INTERRUPTED_EVENT)
    queue.put_overbound(None)
