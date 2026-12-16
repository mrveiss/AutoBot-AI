# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Per-task Redis streams and the in-memory event stream are bounded (#23256)."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from autobot_shared.eventually import eventually
from events import stream_manager
from events.stream_config import EventStreamConfig
from events.stream_manager import InMemoryEventStreamManager, RedisEventStreamManager
from events.types import AgentEvent, EventType


@pytest.mark.asyncio
async def test_per_task_xadd_carries_an_approximate_maxlen():
    config = EventStreamConfig(max_task_stream_length=7)
    manager = RedisEventStreamManager(config)
    redis = MagicMock()
    for name in ("hset", "expire", "xadd", "publish", "sadd"):
        setattr(redis, name, AsyncMock())
    manager._redis = redis

    await manager.publish(AgentEvent(event_type=EventType.MESSAGE, task_id="t1"))

    task_calls = [c for c in redis.xadd.await_args_list if c.args[0] == f"{config.task_stream_prefix}t1"]
    assert len(task_calls) == 1
    assert task_calls[0].kwargs == {"maxlen": 7, "approximate": True}


def test_task_stream_default_bound_is_env_backed():
    assert EventStreamConfig().max_task_stream_length == stream_manager.EventStreamConfig().max_task_stream_length >= 1


@pytest.mark.asyncio
async def test_in_memory_stream_evicts_the_oldest_from_every_index(monkeypatch):
    monkeypatch.setattr(stream_manager, "MEMORY_MAX_EVENTS", 2)
    manager = InMemoryEventStreamManager()
    events = [AgentEvent(event_type=EventType.MESSAGE, task_id="t1") for _ in range(3)]
    for event in events:
        await manager.publish(event)

    assert await manager.get_event(events[0].event_id) is None
    assert [e.event_id for e in await manager.get_task_events("t1")] == [events[1].event_id, events[2].event_id]
    assert len(manager._stream) == 2


@pytest.mark.asyncio
async def test_in_memory_subscriber_queue_drops_oldest_with_a_metric(monkeypatch):
    from autobot_shared.monitoring.prometheus_metrics import get_metrics_manager

    labels = {"namespace": "queues", "reason": "event_subscriber_dropped_oldest"}
    registry = get_metrics_manager().registry
    before = registry.get_sample_value("autobot_websocket_messages_dropped_total", labels) or 0.0
    monkeypatch.setattr(stream_manager, "SUBSCRIBER_QUEUE_MAX", 1)
    manager = InMemoryEventStreamManager()
    stream = manager.subscribe()
    reader = asyncio.ensure_future(stream.__anext__())
    await asyncio.sleep(0)  # subscriber registered, waiting
    newest = [AgentEvent(event_type=EventType.MESSAGE) for _ in range(3)]
    for event in newest:
        await manager.publish(event)

    assert (await reader).event_id == newest[-1].event_id, "the newest event is kept"
    assert registry.get_sample_value("autobot_websocket_messages_dropped_total", labels) == before + 2
    await stream.aclose()


@pytest.mark.asyncio
async def test_delete_task_events_removes_payloads_whose_stream_entry_was_trimmed():
    config = EventStreamConfig()
    manager = RedisEventStreamManager(config)
    redis = MagicMock()
    redis.xrange = AsyncMock(return_value=[("1-0", {"event_id": "kept"})])  # "trimmed" is gone from the stream
    redis.smembers = AsyncMock(return_value={b"kept", b"trimmed"})
    redis.delete = AsyncMock()
    manager._redis = redis

    await manager.delete_task_events("t1")

    deleted = {c.args[0] for c in redis.delete.await_args_list}
    assert {f"{config.event_hash_prefix}kept", f"{config.event_hash_prefix}trimmed"} <= deleted
    assert f"{config.task_index_prefix}t1" in deleted


@pytest.mark.asyncio
async def test_publish_indexes_the_event_id_for_deletion_beside_the_task_stream():
    config = EventStreamConfig()
    manager = RedisEventStreamManager(config)
    redis = MagicMock()
    for name in ("hset", "expire", "xadd", "publish", "sadd"):
        setattr(redis, name, AsyncMock())
    manager._redis = redis
    event = AgentEvent(event_type=EventType.MESSAGE, task_id="t1")

    await manager.publish(event)

    redis.sadd.assert_awaited_once_with(f"{config.task_index_prefix}t1", event.event_id)


@pytest.mark.asyncio
async def test_a_payload_published_twice_survives_the_first_occurrence_being_evicted(monkeypatch):
    monkeypatch.setattr(stream_manager, "MEMORY_MAX_EVENTS", 2)
    manager = InMemoryEventStreamManager()
    repeated = AgentEvent(event_type=EventType.MESSAGE, task_id="t1")
    other = AgentEvent(event_type=EventType.MESSAGE, task_id="t1")
    for event in (repeated, repeated, other):
        await manager.publish(event)

    assert await manager.get_event(repeated.event_id) is repeated
    assert [e.event_id for e in await manager.get_latest(5)] == [other.event_id, repeated.event_id]
    third = AgentEvent(event_type=EventType.MESSAGE, task_id="t1")
    await manager.publish(third)  # now the last occurrence leaves
    assert await manager.get_event(repeated.event_id) is None


@pytest.mark.asyncio
async def test_an_approval_response_is_not_evicted_by_a_later_message(monkeypatch):
    monkeypatch.setattr(stream_manager, "SUBSCRIBER_QUEUE_MAX", 1)
    manager = InMemoryEventStreamManager()
    stream = manager.subscribe()
    reader = asyncio.ensure_future(stream.__anext__())
    await eventually(lambda: manager._subscribers, watch=reader)
    approval = AgentEvent(event_type=EventType.APPROVAL_RESPONSE)
    await manager.publish(AgentEvent(event_type=EventType.MESSAGE))
    await manager.publish(approval)
    await manager.publish(AgentEvent(event_type=EventType.MESSAGE))

    assert (await asyncio.wait_for(reader, 0.5)).event_id == approval.event_id  # the messages around it were shed
    await stream.aclose()
