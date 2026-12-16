# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A queued index entry is reserved, not removed: a drain that dies before the launch loses nothing (#23264)."""

import asyncio
from collections import deque
from unittest.mock import AsyncMock

import pytest

from api.codebase_analytics import index_queue_reservation as res
from api.codebase_analytics import progress_tracker
from api.codebase_analytics.endpoints import indexing
from api.codebase_analytics.index_dedup import CONTENDED

ATLAS = {"source_id": "atlas", "root_path": "/clone/atlas"}
TTL_MS = res.INDEX_RESERVATION_TTL_S * 1000


class FakeRedis:
    """The calls the reservation makes. Each script is modelled by identity, with the semantics of its Lua."""

    def __init__(self):
        self.lists, self.zsets = {}, {}

    async def eval(self, script, _numkeys, first, second, raw, *rest):
        if script is res._RESERVE_LUA:  # LREM the queue, ZADD the reserved set, in one step
            if raw not in self.lists.get(first, []):
                return None
            self.lists[first].remove(raw)
            self.zsets.setdefault(second, {})[raw] = float(rest[0])
            return raw
        if script is res._REQUEUE_LUA:  # ZREM the reservation, RPUSH the queue, only when the ZREM removed it
            if self.zsets.get(first, {}).pop(raw, None) is None:
                return 0
            self.lists.setdefault(second, []).append(raw)
            return 1
        return 0  # the by-source queue filter (#23018): not under test here

    async def zrem(self, key, raw):
        return int(self.zsets.get(key, {}).pop(raw, None) is not None)

    async def zrangebyscore(self, key, _low, high):
        return [raw for raw, score in self.zsets.get(key, {}).items() if score <= high]

    async def rpush(self, key, raw):
        self.lists.setdefault(key, []).append(raw)

    async def lrange(self, key, _start, _stop):
        return list(self.lists.get(key, []))


@pytest.fixture
def env(monkeypatch):
    """A fake Redis behind every accessor, a settable clock, the sources whose run claim is live, a recording launch."""
    redis, live, clock = FakeRedis(), {}, {"now": 1_000_000.0}
    monkeypatch.setattr(progress_tracker, "get_async_redis_client", AsyncMock(return_value=redis))
    monkeypatch.setattr(res, "claim_redis", AsyncMock(return_value=redis))
    monkeypatch.setattr(res, "running_task_for", AsyncMock(side_effect=live.get))
    monkeypatch.setattr(progress_tracker, "running_task_for", AsyncMock(side_effect=live.get))
    monkeypatch.setattr(res, "_now_ms", lambda: clock["now"])
    monkeypatch.setattr(indexing, "_index_queue", deque())
    monkeypatch.setattr(indexing, "claim_run", AsyncMock(return_value=None))
    monkeypatch.setattr(indexing, "_launch_job", AsyncMock())
    monkeypatch.setattr(indexing, "_purge_queued_duplicates", AsyncMock())
    monkeypatch.setattr(indexing, "_active_tasks", {})
    monkeypatch.setattr(indexing, "_current_indexing_task_id", None)
    queue_raw = res.entry_raw(ATLAS)
    redis.lists[res.QUEUE_REDIS_KEY] = [queue_raw]
    return type("Env", (), {"redis": redis, "live": live, "clock": clock, "raw": queue_raw})


def _queue(env):
    return env.redis.lists.get(res.QUEUE_REDIS_KEY, [])


def _reserved(env):
    return env.redis.zsets.get(res.RESERVED_REDIS_KEY, {})


async def _dequeue_and_start() -> bool:
    assert await progress_tracker._pop_queue_entry_redis(ATLAS) is True
    return await indexing._start_queued_entry(dict(ATLAS))


@pytest.mark.asyncio
async def test_dequeue_moves_the_entry_into_a_reservation_scored_by_its_expiry(env):
    assert await progress_tracker._pop_queue_entry_redis(ATLAS) is True
    assert _queue(env) == [] and _reserved(env) == {env.raw: env.clock["now"] + TTL_MS}
    assert await progress_tracker._pop_queue_entry_redis(ATLAS) is False  # gone: another worker's copy is stale


@pytest.mark.asyncio
async def test_the_reservation_is_acknowledged_only_after_the_launch(env):
    async def launch(*_args):
        assert env.raw in _reserved(env)  # still reserved while the job starts

    indexing._launch_job.side_effect = launch
    assert await _dequeue_and_start() is True
    assert _reserved(env) == {} and _queue(env) == []


@pytest.mark.asyncio
async def test_a_deliberate_drop_acknowledges(env):
    indexing.claim_run.return_value = "task-of-the-running-job"
    assert await _dequeue_and_start() is False
    assert _reserved(env) == {} and _queue(env) == [] and not indexing._launch_job.await_count


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["contended", "launch_raises"])
async def test_a_requeue_is_acknowledged_after_the_entry_is_queued_again(env, failure):
    if failure == "contended":
        indexing.claim_run.return_value = CONTENDED
    else:
        indexing._launch_job.side_effect = RuntimeError("cannot launch")
    assert await _dequeue_and_start() is False
    assert _reserved(env) == {} and _queue(env) == [env.raw]


@pytest.mark.asyncio
async def test_a_drain_killed_between_dequeue_and_launch_leaves_the_reservation(env):
    indexing._launch_job.side_effect = asyncio.CancelledError()  # the task is abandoned: no handler acknowledges
    with pytest.raises(asyncio.CancelledError):
        await _dequeue_and_start()
    assert _queue(env) == [] and list(_reserved(env)) == [env.raw]


@pytest.mark.asyncio
async def test_a_killed_drain_is_recovered_by_the_next_drain_and_runs_once(env):
    indexing._launch_job.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await _dequeue_and_start()
    indexing._launch_job.side_effect = None
    indexing._launch_job.reset_mock()
    await indexing._drain_pass()  # not expired yet: another worker may still be launching it
    assert not indexing._launch_job.await_count
    env.clock["now"] += TTL_MS + 1
    await indexing._drain_pass()
    await indexing._drain_pass()
    assert indexing._launch_job.await_count == 1
    assert _reserved(env) == {} and _queue(env) == []


@pytest.mark.asyncio
async def test_recovery_requeues_an_expired_reservation_with_no_live_claim(env):
    await progress_tracker._pop_queue_entry_redis(ATLAS)
    local = deque()
    assert await progress_tracker.recover_index_queue_into(asyncio.Lock(), local) == 0  # not expired
    env.clock["now"] += TTL_MS + 1
    assert await progress_tracker.recover_index_queue_into(asyncio.Lock(), local) == 1
    assert [e["source_id"] for e in local] == ["atlas"] and _reserved(env) == {}


@pytest.mark.asyncio
async def test_an_expired_reservation_with_a_live_claim_is_never_requeued_or_launched(env):
    await progress_tracker._pop_queue_entry_redis(ATLAS)
    env.live["source:atlas"] = "task-of-the-running-job"
    env.clock["now"] += TTL_MS + 1
    assert await progress_tracker.recover_index_queue_into(asyncio.Lock(), deque()) == 0
    await indexing._drain_pass()
    assert _queue(env) == [] and not indexing._launch_job.await_count
    assert _reserved(env) == {}  # the source runs: the stale reservation is a drop, not a second launch


@pytest.mark.asyncio
async def test_a_claim_that_cannot_be_read_keeps_the_reservation(env, monkeypatch):
    await progress_tracker._pop_queue_entry_redis(ATLAS)
    env.clock["now"] += TTL_MS + 1
    monkeypatch.setattr(res, "claim_redis", AsyncMock(return_value=None))
    assert await res.requeue_expired(env.redis) == 0
    assert list(_reserved(env)) == [env.raw] and _queue(env) == []
