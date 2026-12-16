# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A queued index entry is reserved, not removed: a drain that dies before the launch loses nothing (#23264)."""

import asyncio
from collections import deque
from unittest.mock import AsyncMock

import fakeredis
import pytest
import pytest_asyncio

from api.codebase_analytics import index_queue_reservation as res
from api.codebase_analytics import progress_tracker
from api.codebase_analytics.endpoints import indexing
from api.codebase_analytics.index_dedup import CONTENDED

ATLAS = {"source_id": "atlas", "root_path": "/clone/atlas"}
TTL_MS = res.INDEX_RESERVATION_TTL_S * res.MS_PER_S


@pytest_asyncio.fixture
async def env(monkeypatch):
    """A real-Lua fake Redis behind every accessor, the sources whose run claim is live."""
    redis = fakeredis.FakeAsyncRedis(server=fakeredis.FakeServer(), decode_responses=True)  # the production default
    live = {}
    monkeypatch.setattr(progress_tracker, "get_async_redis_client", AsyncMock(return_value=redis))
    monkeypatch.setattr(res, "get_async_redis_client", AsyncMock(return_value=redis))
    monkeypatch.setattr(res, "claim_redis", AsyncMock(return_value=redis))
    monkeypatch.setattr(res, "running_task_for", AsyncMock(side_effect=live.get))
    monkeypatch.setattr(progress_tracker, "running_task_for", AsyncMock(side_effect=live.get))
    monkeypatch.setattr(indexing, "_index_queue", deque())
    monkeypatch.setattr(indexing, "claim_run", AsyncMock(return_value=None))
    monkeypatch.setattr(indexing, "_launch_job", AsyncMock())
    monkeypatch.setattr(indexing, "_purge_queued_duplicates", AsyncMock())
    monkeypatch.setattr(indexing, "_active_tasks", {})
    monkeypatch.setattr(indexing, "_current_indexing_task_id", None)
    queue_raw = res.entry_raw(ATLAS)
    await redis.rpush(res.QUEUE_REDIS_KEY, queue_raw)
    yield type("Env", (), {"redis": redis, "live": live, "raw": queue_raw})
    await redis.aclose()


async def _queue(env):
    return await env.redis.lrange(res.QUEUE_REDIS_KEY, 0, -1)


async def _reserved(env):
    """The reserved set as {raw entry: expiry}."""
    return dict(await env.redis.zrange(res.RESERVED_REDIS_KEY, 0, -1, withscores=True))


async def _lapse(env):
    """Put every reservation's expiry in the past: the Redis clock is the only clock, so the score is set."""
    for raw in await _reserved(env):
        await env.redis.zadd(res.RESERVED_REDIS_KEY, {raw: 0})


async def _now_ms(env) -> int:
    seconds, micros = await env.redis.time()
    return seconds * res.MS_PER_S + micros // res.MS_PER_S


async def _dequeue_and_start() -> bool:
    assert await progress_tracker._pop_queue_entry_redis(ATLAS) is True
    return await indexing._start_queued_entry(dict(ATLAS))


@pytest.mark.asyncio
async def test_dequeue_moves_the_entry_into_a_reservation_scored_by_its_expiry(env):
    before = await _now_ms(env)
    assert await progress_tracker._pop_queue_entry_redis(ATLAS) is True
    after = await _now_ms(env)
    reserved = await _reserved(env)
    assert (await _queue(env)) == [] and list(reserved) == [env.raw]
    assert before + TTL_MS <= reserved[env.raw] <= after + TTL_MS  # scored by its expiry on the Redis clock
    assert await progress_tracker._pop_queue_entry_redis(ATLAS) is False  # gone: another worker's copy is stale


@pytest.mark.asyncio
async def test_the_reservation_is_acknowledged_only_after_the_launch(env):
    async def launch(*_args):
        assert env.raw in (await _reserved(env))  # still reserved while the job starts

    indexing._launch_job.side_effect = launch
    assert await _dequeue_and_start() is True
    assert (await _reserved(env)) == {} and (await _queue(env)) == []


@pytest.mark.asyncio
async def test_a_deliberate_drop_acknowledges(env):
    indexing.claim_run.return_value = "task-of-the-running-job"
    assert await _dequeue_and_start() is False
    assert (await _reserved(env)) == {} and (await _queue(env)) == [] and not indexing._launch_job.await_count


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["contended", "launch_raises"])
async def test_a_requeue_is_acknowledged_after_the_entry_is_queued_again(env, failure):
    if failure == "contended":
        indexing.claim_run.return_value = CONTENDED
    else:
        indexing._launch_job.side_effect = RuntimeError("cannot launch")
    assert await _dequeue_and_start() is False
    assert (await _reserved(env)) == {} and (await _queue(env)) == [env.raw]


@pytest.mark.asyncio
async def test_a_drain_killed_between_dequeue_and_launch_leaves_the_reservation(env):
    indexing._launch_job.side_effect = asyncio.CancelledError()  # the task is abandoned: no handler acknowledges
    with pytest.raises(asyncio.CancelledError):
        await _dequeue_and_start()
    assert (await _queue(env)) == [] and list(await _reserved(env)) == [env.raw]


@pytest.mark.asyncio
async def test_a_killed_drain_is_recovered_by_the_next_drain_and_runs_once(env):
    indexing._launch_job.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await _dequeue_and_start()
    indexing._launch_job.side_effect = None
    indexing._launch_job.reset_mock()
    await indexing._drain_pass()  # not expired yet: another worker may still be launching it
    assert not indexing._launch_job.await_count
    await _lapse(env)
    await indexing._drain_pass()
    await indexing._drain_pass()
    assert indexing._launch_job.await_count == 1
    assert (await _reserved(env)) == {} and (await _queue(env)) == []


@pytest.mark.asyncio
async def test_recovery_requeues_an_expired_reservation_with_no_live_claim(env):
    await progress_tracker._pop_queue_entry_redis(ATLAS)
    local = deque()
    assert await progress_tracker.recover_index_queue_into(asyncio.Lock(), local) == 0  # not expired
    await _lapse(env)
    assert await progress_tracker.recover_index_queue_into(asyncio.Lock(), local) == 1
    assert [e["source_id"] for e in local] == ["atlas"] and (await _reserved(env)) == {}


@pytest.mark.asyncio
async def test_an_expired_reservation_with_a_live_claim_is_never_requeued_or_launched(env):
    await progress_tracker._pop_queue_entry_redis(ATLAS)
    env.live["source:atlas"] = "task-of-the-running-job"
    await _lapse(env)
    assert await progress_tracker.recover_index_queue_into(asyncio.Lock(), deque()) == 0
    await indexing._drain_pass()
    assert (await _queue(env)) == [] and not indexing._launch_job.await_count
    assert (await _reserved(env)) == {}  # the source runs: the stale reservation is a drop, not a second launch


@pytest.mark.asyncio
async def test_a_claim_that_cannot_be_read_keeps_the_reservation(env, monkeypatch):
    await progress_tracker._pop_queue_entry_redis(ATLAS)
    await _lapse(env)
    monkeypatch.setattr(res, "claim_redis", AsyncMock(return_value=None))
    assert await res.requeue_expired(env.redis) == 0
    assert list(await _reserved(env)) == [env.raw] and (await _queue(env)) == []


@pytest.mark.asyncio
async def test_an_unreadable_reservation_is_logged_once_and_acknowledged(env, caplog):
    await env.redis.zadd(res.RESERVED_REDIS_KEY, {"not json": 0})
    with caplog.at_level("WARNING"):
        assert await res.requeue_expired(env.redis) == 0
        assert await res.requeue_expired(env.redis) == 0
    assert list(await _reserved(env)) == [] and await _queue(env) == [env.raw]
    assert [r.getMessage() for r in caplog.records].count(
        "Reserved index entry is not readable and is dropped: not json"
    ) == 1
