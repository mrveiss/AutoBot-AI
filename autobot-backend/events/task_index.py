# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Deletion index and in-memory eviction for the event stream managers (#23256).

The Redis task stream is trimmed to a bounded history, so it cannot be the only record of which event
payloads a task owns: ``delete_task_events`` would miss the payload of every trimmed event until its TTL
expires. The set kept here is independent of that trim. Split out of ``stream_manager`` (at its file-size
ceiling).
"""

from collections import Counter, deque
from typing import Any

from events.stream_config import EventStreamConfig
from events.types import AgentEvent


def _task_index_key(config: EventStreamConfig, task_id: str) -> str:
    return f"{config.task_index_prefix}{task_id}"


async def index_task_event(redis_client: Any, config: EventStreamConfig, event: AgentEvent) -> None:
    """Record *event*'s id under its task, outliving the bounded task stream (same TTL as the payload)."""
    key = _task_index_key(config, event.task_id)
    await redis_client.sadd(key, event.event_id)
    await redis_client.expire(key, config.event_data_ttl)


async def indexed_task_event_ids(redis_client: Any, config: EventStreamConfig, task_id: str) -> set[str]:
    """Every event id ever indexed for *task_id* (whether or not its stream entry was trimmed)."""
    members = await redis_client.smembers(_task_index_key(config, task_id))
    return {m.decode("utf-8") if isinstance(m, bytes) else m for m in members}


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
