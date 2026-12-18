# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A queued index entry is reserved, not removed: a drain that dies before the launch loses nothing (#23264)."""

import asyncio
from collections import deque
from unittest.mock import AsyncMock, MagicMock

import fakeredis
import pytest
import pytest_asyncio

from api.codebase_analytics import index_dedup
from api.codebase_analytics import index_queue_reservation as res
from api.codebase_analytics import progress_tracker
from api.codebase_analytics.endpoints import indexing
from api.codebase_analytics.index_dedup import CONTENDED
from autobot_shared.eventually import eventually

ATLAS = {"source_id": "atlas", "root_path": "/clone/atlas"}
TTL_MS = res.INDEX_RESERVATION_TTL_S * res.MS_PER_S


@pytest_asyncio.fixture
async def env(monkeypatch):
    """A real-Lua fake Redis behind every accessor, the sources whose run claim is live."""
    redis = fakeredis.FakeAsyncRedis(server=fakeredis.FakeServer(), decode_responses=True)  # the production default
    live = {}
    monkeypatch.setattr(progress_tracker, "get_async_redis_client", AsyncMock(return_value=redis))
    monkeypatch.setattr(res, "get_async_redis_client", AsyncMock(return_value=redis))
    monkeypatch.setattr(index_dedup, "_redis", AsyncMock(return_value=redis))  # the run-claim read
    monkeypatch.setattr(res, "live_task_for", AsyncMock(side_effect=live.get))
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
async def test_recovery_requeues_an_expired_reservation_with_no_live_claim(env, monkeypatch):
    chain = MagicMock()  # the drain retry a not-yet-lapsed reservation arms is owned here, never left running
    monkeypatch.setattr(indexing, "_drain_chain", chain)
    await progress_tracker._pop_queue_entry_redis(ATLAS)
    local = deque()
    assert await progress_tracker.recover_index_queue_into(asyncio.Lock(), local) == 0  # not expired
    chain.start.assert_called_once()  # outstanding: a retry pass is armed to look again
    await _lapse(env)
    assert await progress_tracker.recover_index_queue_into(asyncio.Lock(), local) == 1
    assert [e["source_id"] for e in local] == ["atlas"] and (await _reserved(env)) == {}
    chain.start.assert_called_once()  # re-queued: nothing outstanding, nothing armed again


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
    monkeypatch.setattr(res, "live_task_for", AsyncMock(return_value=index_dedup.UNREADABLE))
    assert await res.requeue_expired(env.redis) == 0
    assert list(await _reserved(env)) == [env.raw] and (await _queue(env)) == []


@pytest.mark.asyncio
async def test_a_holder_read_that_fails_once_never_requeues_a_live_source(env, monkeypatch):
    await progress_tracker._pop_queue_entry_redis(ATLAS)
    await _lapse(env)
    flaky = MagicMock(get=AsyncMock(side_effect=[ConnectionError("read failed"), "task-live"]))  # then a live holder
    monkeypatch.setattr(index_dedup, "_redis", AsyncMock(return_value=flaky))
    monkeypatch.setattr(index_dedup, "_is_live", AsyncMock(return_value=True))
    monkeypatch.setattr(res, "live_task_for", index_dedup.live_task_for)  # the real single read
    assert await res.requeue_expired(env.redis) == 0  # one read, and it failed: keep, never "no holder"
    assert list(await _reserved(env)) == [env.raw] and (await _queue(env)) == []
    assert await res.requeue_expired(env.redis) == 0  # the holder is live: dropped, still never re-queued
    assert (await _reserved(env)) == {} and (await _queue(env)) == []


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


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["contended", "launch_raises"])
async def test_a_local_only_requeue_does_not_acknowledge_the_reservation(env, monkeypatch, failure):
    monkeypatch.setattr(indexing, "_persist_queue_entry", AsyncMock(return_value=False))  # Redis refuses the re-queue
    if failure == "contended":
        indexing.claim_run.return_value = CONTENDED
    else:
        indexing._launch_job.side_effect = RuntimeError("cannot launch")
    assert await _dequeue_and_start() is False
    assert list(await _reserved(env)) == [env.raw]  # the only Redis copy stays, so recovery can re-queue it
    assert [e.get("local_only") for e in indexing._index_queue] == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize("source_runs", [False, True])
async def test_a_stale_snapshot_does_not_settle_a_newer_reservation(env, source_runs):
    await progress_tracker._pop_queue_entry_redis(ATLAS)
    await _lapse(env)
    flat = await env.redis.eval(res._LAPSED_LUA, 1, res.RESERVED_REDIS_KEY)
    raw, stale_score = flat[0], flat[1]
    await progress_tracker._persist_queue_entry(ATLAS)  # the entry was queued again ...
    await progress_tracker._pop_queue_entry_redis(ATLAS)  # ... and reserved anew: same raw member, a fresh expiry
    fresh = await _reserved(env)
    env.live["source:atlas"] = "task" if source_runs else None
    assert await res._settle_expired(env.redis, raw, stale_score) == 0
    assert await _reserved(env) == fresh and (await _queue(env)) == []  # not re-queued, not dropped


@pytest.mark.asyncio
async def test_an_outstanding_reservation_is_pending_work_for_the_drain(env):
    await progress_tracker._pop_queue_entry_redis(ATLAS)
    assert (await _queue(env)) == [] and await res.outstanding_reservations() == 1
    assert await indexing._drain_pass() is True  # nothing queued, nothing running, one reservation not yet lapsed
    await res.ack_queue_entry_redis(ATLAS)
    assert await indexing._drain_pass() is False


@pytest.mark.asyncio
async def test_the_drain_chain_keeps_rescheduling_until_the_reservation_is_settled(env, monkeypatch):
    monkeypatch.setattr(indexing, "KEEPALIVE_INTERVAL_S", 0.01)
    monkeypatch.setattr(indexing, "INDEX_CLAIM_TTL_S", 0.01)  # the backoff stays env-backed; the test shortens it
    passes, real_pass = [], indexing._drain_pass

    async def counted():
        passes.append(await real_pass())
        return passes[-1]

    monkeypatch.setattr(indexing, "_drain_pass", counted)
    await progress_tracker._pop_queue_entry_redis(ATLAS)  # reserved by a worker that then died: not lapsed yet
    indexing.arm_drain_retry()
    try:
        await eventually(lambda: len(passes) >= 3, deadline=5)
        assert all(passes) and indexing._drain_chain.pending() and not indexing._launch_job.await_count
        await _lapse(env)
        await eventually(lambda: indexing._launch_job.await_count == 1, deadline=5)  # recovered by the chain itself
        await eventually(lambda: not indexing._drain_chain.pending(), deadline=5)  # settled: the chain ends
    finally:
        indexing._drain_chain._task.cancel()
    assert (await _reserved(env)) == {} and (await _queue(env)) == []


@pytest.mark.asyncio
async def test_startup_recovery_schedules_a_pass_only_when_a_reservation_is_outstanding(env, monkeypatch):
    chain = MagicMock()
    monkeypatch.setattr(indexing, "_drain_chain", chain)
    await progress_tracker.recover_index_queue_into(asyncio.Lock(), deque())  # control: the queue holds ATLAS only
    chain.start.assert_not_called()  # recovery kept the one durable ATLAS entry, so the queue still holds it
    await progress_tracker._pop_queue_entry_redis(ATLAS)  # a worker died holding it, not lapsed at startup
    assert (await _queue(env)) == []  # the reservation is the only copy left
    assert await progress_tracker.recover_index_queue_into(asyncio.Lock(), deque()) == 0
    chain.start.assert_called_once_with(indexing._drain_pass, indexing.KEEPALIVE_INTERVAL_S, indexing.INDEX_CLAIM_TTL_S)
