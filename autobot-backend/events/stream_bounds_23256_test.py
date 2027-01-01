# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Per-task Redis streams and the in-memory event stream are bounded (#23256)."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from autobot_shared.env_registry import REGISTRY
from autobot_shared.eventually import eventually
from autobot_shared.testkit.module_loader import load_module_from_path
from events import stream_config, stream_manager, subscriber_fanout
from events.stream_config import EventStreamConfig
from events.stream_manager import InMemoryEventStreamManager, RedisEventStreamManager
from events.types import AgentEvent, EventType
from testkit.fake_redis_pipeline import FakeAsyncPipeline


@pytest.mark.asyncio
async def test_per_task_xadd_carries_an_approximate_maxlen():
    config = EventStreamConfig(max_task_stream_length=7)
    manager = RedisEventStreamManager(config)
    redis = MagicMock()
    for name in ("hset", "expire", "xadd", "publish"):
        setattr(redis, name, AsyncMock())
    redis.pipeline = lambda **_: FakeAsyncPipeline()
    manager._redis = redis

    await manager.publish(AgentEvent(event_type=EventType.MESSAGE, task_id="t1"))

    task_calls = [c for c in redis.xadd.await_args_list if c.args[0] == f"{config.task_stream_prefix}t1"]
    assert len(task_calls) == 1
    assert task_calls[0].kwargs == {"maxlen": 7, "approximate": True}


def test_task_stream_default_bound_is_env_backed():
    assert EventStreamConfig().max_task_stream_length == stream_manager.EventStreamConfig().max_task_stream_length >= 1


def test_the_main_streams_length_and_a_task_streams_lifetime_come_from_the_environment(monkeypatch):
    """#14894: a name misspelled in the reader would leave the default in place."""
    limits = {"AUTOBOT_EVENT_STREAM_MAX_LENGTH": "max_stream_length"}
    limits["AUTOBOT_EVENT_STREAM_TASK_TTL_SECONDS"] = "task_stream_ttl"
    for name in limits:
        monkeypatch.delenv(name, raising=False)
    probe = load_module_from_path("event_stream_config_probe", stream_config.__file__, transient=True)
    assert all(getattr(probe.EventStreamConfig(), field) == REGISTRY[name].default for name, field in limits.items())
    for name in limits:
        monkeypatch.setenv(name, "77")
    probe = load_module_from_path("event_stream_config_probe", stream_config.__file__, transient=True)
    assert all(getattr(probe.EventStreamConfig(), field) == 77 for field in limits.values())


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


def _ceiling(monkeypatch, bound, hard):
    monkeypatch.setattr(subscriber_fanout, "SUBSCRIBER_QUEUE_MAX", bound)
    monkeypatch.setattr(subscriber_fanout, "SUBSCRIBER_HARD_MAX", hard)


def _ended_count(labels):
    from autobot_shared.monitoring.prometheus_metrics import get_metrics_manager

    registry = get_metrics_manager().registry
    return registry.get_sample_value("autobot_websocket_messages_dropped_total", labels) or 0.0


_ENDED = {"namespace": "queues", "reason": "event_subscriber_ended_at_ceiling"}


async def _register(manager, count=1):
    """Start *count* subscriptions (not yet reading); returns (streams, readers-factory)."""
    streams = [manager.subscribe() for _ in range(count)]
    readers = [asyncio.ensure_future(stream.__anext__()) for stream in streams]
    await eventually(lambda: len(manager._subscribers) == count, watch=readers[0])
    return streams, readers


@pytest.mark.asyncio
async def test_in_memory_stalled_subscriber_keeps_every_message_in_order_up_to_the_ceiling(monkeypatch):
    _ceiling(monkeypatch, 2, 6)
    manager = InMemoryEventStreamManager()
    (stream,), (first_read,) = await _register(manager)
    sent = [AgentEvent(event_type=EventType.MESSAGE) for _ in range(6)]  # past the bound of 2, up to the ceiling
    before = _ended_count(_ENDED)
    for event in sent:
        await manager.publish(event)

    got = [await asyncio.wait_for(first_read, 0.5)]
    got += [await asyncio.wait_for(stream.__anext__(), 0.5) for _ in range(5)]
    assert [e.event_id for e in got] == [e.event_id for e in sent], "nothing dropped below the ceiling, in order"
    assert _ended_count(_ENDED) == before and len(manager._subscribers) == 1
    await stream.aclose()


@pytest.mark.asyncio
async def test_in_memory_publish_never_blocks_on_a_stalled_subscriber(monkeypatch):
    _ceiling(monkeypatch, 1, 100)
    manager = InMemoryEventStreamManager()
    (stalled, reading), (_, reading_first) = await _register(manager, 2)
    sent = [AgentEvent(event_type=EventType.MESSAGE) for _ in range(5)]

    async def publish_all():
        for event in sent:
            await manager.publish(event)

    await asyncio.wait_for(publish_all(), 0.5)  # a blocked publish would time out
    got = [await asyncio.wait_for(reading_first, 0.5)]
    got += [await asyncio.wait_for(reading.__anext__(), 0.5) for _ in range(4)]
    assert [e.event_id for e in got] == [e.event_id for e in sent], "the other subscriber kept receiving"
    await stalled.aclose()
    await reading.aclose()


@pytest.mark.asyncio
async def test_in_memory_subscription_at_the_ceiling_is_ended_with_a_metric(monkeypatch):
    _ceiling(monkeypatch, 1, 3)
    manager = InMemoryEventStreamManager()
    (stalled, reading), (stalled_first, reading_first) = await _register(manager, 2)
    reading_queue = manager._subscribers[1]
    before = _ended_count(_ENDED)
    sent = [AgentEvent(event_type=EventType.MESSAGE) for _ in range(5)]
    await manager.publish(sent[0])
    await asyncio.wait_for(asyncio.gather(stalled_first, reading_first), 0.5)  # both read one, then `stalled` stalls
    for event in sent[1:4]:  # the stalled queue now holds 3 = the ceiling; the reader keeps up
        await manager.publish(event)
        assert (await asyncio.wait_for(reading.__anext__(), 0.5)).event_id == event.event_id
    await manager.publish(sent[4])  # ends the stalled subscription only

    got = [await asyncio.wait_for(stalled.__anext__(), 0.5) for _ in range(3)]
    assert [e.event_id for e in got] == [e.event_id for e in sent[1:4]], "drained in full before the end"
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(stalled.__anext__(), 0.5)
    assert _ended_count(_ENDED) == before + 1
    assert manager._subscribers == [reading_queue], "only the ended subscription was removed"
    assert (await asyncio.wait_for(reading.__anext__(), 0.5)).event_id == sent[4].event_id
    await reading.aclose()


@pytest.mark.asyncio
async def test_in_memory_reading_subscriber_is_never_ended(monkeypatch):
    _ceiling(monkeypatch, 1, 3)
    manager = InMemoryEventStreamManager()
    (stream,), (first_read,) = await _register(manager)
    before = _ended_count(_ENDED)
    sent = [AgentEvent(event_type=EventType.MESSAGE) for _ in range(20)]  # far past the ceiling, but consumed
    got = []
    for index, event in enumerate(sent):
        await manager.publish(event)
        got.append(await asyncio.wait_for(first_read if index == 0 else stream.__anext__(), 0.5))

    assert [e.event_id for e in got] == [e.event_id for e in sent]
    assert _ended_count(_ENDED) == before and len(manager._subscribers) == 1
    await stream.aclose()


@pytest.mark.asyncio
async def test_delete_task_events_removes_payloads_whose_stream_entry_was_trimmed():
    config = EventStreamConfig()
    manager = RedisEventStreamManager(config)
    redis = MagicMock()
    redis.xrange = AsyncMock(return_value=[("1-0", {"event_id": "kept"})])  # "trimmed" is gone from the stream
    redis.zrange = AsyncMock(return_value=[b"kept", b"trimmed"])
    redis.delete = AsyncMock()
    manager._redis = redis

    await manager.delete_task_events("t1")

    deleted = {key for c in redis.delete.await_args_list for key in c.args}
    assert {f"{config.event_hash_prefix}kept", f"{config.event_hash_prefix}trimmed"} <= deleted
    assert f"{config.task_index_prefix}t1" in deleted


def _publishing_manager(config, pipe):
    manager = RedisEventStreamManager(config)
    redis = MagicMock()
    for name in ("hset", "expire", "xadd", "publish"):
        setattr(redis, name, AsyncMock())
    redis.pipeline = lambda **_: pipe
    manager._redis = redis
    return manager, redis


@pytest.mark.asyncio
async def test_publish_indexes_the_event_id_in_one_bounded_pipeline_with_a_ttl():
    config = EventStreamConfig(max_task_stream_length=7)
    pipe = FakeAsyncPipeline()
    manager, _ = _publishing_manager(config, pipe)
    event = AgentEvent(event_type=EventType.MESSAGE, task_id="t1")

    await manager.publish(event)

    key = f"{config.task_index_prefix}t1"
    by_name = {name: args for name, *args in pipe.executed[0]}
    assert [name for name, *_ in pipe.executed[0]] == ["zadd", "zremrangebyscore", "zremrangebyrank", "expire"]
    assert list(by_name["zadd"][1]) == [event.event_id] and by_name["zadd"][0] == key
    assert by_name["expire"] == [key, config.event_data_ttl], "the index key must carry a TTL"


@pytest.mark.asyncio
async def test_the_index_is_trimmed_by_age_and_by_the_cap():
    config = EventStreamConfig(max_task_stream_length=7, event_data_ttl=100)
    pipe = FakeAsyncPipeline()
    manager, _ = _publishing_manager(config, pipe)

    await manager.publish(AgentEvent(event_type=EventType.MESSAGE, task_id="t1"))

    by_name = {name: tuple(args) for name, *args in pipe.executed[0]}
    key, low, cutoff = by_name["zremrangebyscore"]
    assert (key, low) == (f"{config.task_index_prefix}t1", "-inf")
    assert cutoff == pytest.approx(by_name["zadd"][1][next(iter(by_name["zadd"][1]))] - 100), "older than the TTL"
    cap = 7 * stream_config.TASK_INDEX_LENGTH_FACTOR
    assert by_name["zremrangebyrank"] == (f"{config.task_index_prefix}t1", 0, -(cap + 1)), "keeps the newest `cap`"


@pytest.mark.asyncio
async def test_an_index_write_failure_is_logged_and_does_not_stop_the_pubsub_publish(caplog):
    failing = FakeAsyncPipeline(execute_error=ConnectionError("redis down"))
    manager, redis = _publishing_manager(EventStreamConfig(), failing)

    with caplog.at_level("WARNING"):
        await manager.publish(AgentEvent(event_type=EventType.MESSAGE, task_id="t1"))

    redis.publish.assert_awaited_once()
    assert "Task event index write failed" in caplog.text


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
async def test_an_approval_response_is_kept_among_later_messages(monkeypatch):
    _ceiling(monkeypatch, 1, 10)
    manager = InMemoryEventStreamManager()
    (stream,), (reader,) = await _register(manager)
    approval = AgentEvent(event_type=EventType.APPROVAL_RESPONSE)
    await manager.publish(AgentEvent(event_type=EventType.MESSAGE))
    await manager.publish(approval)
    await manager.publish(AgentEvent(event_type=EventType.MESSAGE))

    got = [await asyncio.wait_for(reader, 0.5)] + [await asyncio.wait_for(stream.__anext__(), 0.5) for _ in range(2)]
    assert approval.event_id in [e.event_id for e in got], "the control event is delivered, none is shed"
    await stream.aclose()
