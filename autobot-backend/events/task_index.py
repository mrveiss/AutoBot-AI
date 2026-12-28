# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Deletion index and in-memory eviction for the event stream managers (#23256).

The Redis task stream is trimmed to a bounded history, so it cannot be the only record of which event
payloads a task owns: ``delete_task_events`` would miss the payload of every trimmed event until its TTL
expires. The sorted set kept here is independent of that trim. Split out of ``stream_manager`` (at its file-size
ceiling).
"""

import time
from collections import Counter, deque
from typing import Any

from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value
from events.stream_config import TASK_INDEX_LENGTH_FACTOR, EventStreamConfig
from events.types import AgentEvent

logger = get_logger(__name__)


def _task_index_key(config: EventStreamConfig, task_id: str) -> str:
    return f"{config.task_index_prefix}{task_id}"


async def index_task_event(redis_client: Any, config: EventStreamConfig, event: AgentEvent) -> None:
    """Record *event*'s id under its task in a sorted set scored by publish time, bounded two ways.

    Entries older than ``event_data_ttl`` are trimmed (their payload hash has expired too) and the set is
    capped at ``max_task_stream_length * TASK_INDEX_LENGTH_FACTOR`` ids, so a long-running task cannot grow
    it without limit. The four commands go out in ONE pipeline. A failure is logged and does NOT propagate:
    the index is a deletion aid, and must not stop the event's real-time delivery.
    """
    key = _task_index_key(config, event.task_id)
    now = time.time()
    cap = config.max_task_stream_length * TASK_INDEX_LENGTH_FACTOR
    try:
        async with redis_client.pipeline(transaction=False) as pipe:
            pipe.zadd(key, {event.event_id: now})
            pipe.zremrangebyscore(key, "-inf", now - config.event_data_ttl)
            pipe.zremrangebyrank(key, 0, -(cap + 1))
            pipe.expire(key, config.event_data_ttl)
            await pipe.execute()
    except Exception as exc:
        logger.warning("Task event index write failed for task %s (event %s): %s", event.task_id, event.event_id, exc)


async def indexed_task_event_ids(redis_client: Any, config: EventStreamConfig, task_id: str) -> set[str]:
    """Every event id still indexed for *task_id* (whether or not its stream entry was trimmed)."""
    members = await redis_client.zrange(_task_index_key(config, task_id), 0, -1)
    return {decode_redis_value(m) for m in members}


async def drop_task_index(redis_client: Any, config: EventStreamConfig, task_id: str) -> None:
    """Delete the deletion index of *task_id*."""
    await redis_client.delete(_task_index_key(config, task_id))


def evict_overflow(
    stream: deque,
    events: dict[str, AgentEvent],
    task_events: dict[str, list[str]],
    retained: Counter,
    max_events: int,
) -> None:
    """Evict the oldest stream entries beyond *max_events* from every in-memory index.

    The same ``AgentEvent`` can be published more than once, so the payload is kept until the last
    queued occurrence of its id leaves; the task index is updated for each eviction.
    """
    while len(stream) > max_events:
        old_id = stream.popleft()
        retained[old_id] -= 1
        old = events.get(old_id)
        ids = task_events.get(old.task_id) if old and old.task_id else None
        if ids is not None and old_id in ids:
            ids.remove(old_id)
            if not ids:
                del task_events[old.task_id]
        if retained[old_id] <= 0:
            del retained[old_id]
            events.pop(old_id, None)
