# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One index job per source: no duplicate run, no duplicate queue entry (#22435)."""

import asyncio
import inspect
import json
import logging
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import fakeredis
import pytest
import pytest_asyncio

from api.codebase_analytics import index_dedup
from api.codebase_analytics import index_queue_reservation as reservation
from api.codebase_analytics import progress_tracker
from api.codebase_analytics.endpoints import indexing, queue

SHORT_TTL_S = 5  # a claim written with this TTL, before the renewal
ONE_SECOND_MS = 1000
LAPSE_MS = 1  # a TTL that lapses at once
MS_PER_S = reservation.MS_PER_S
RENEW_SLACK_MS = 2000  # how far a TTL read just after a write may have run down
LAST_OWNER_SLACK_MS = 5000


async def _assert_ttl_just_set(redis, key, ttl_s, slack_ms=RENEW_SLACK_MS):
    """The key's remaining TTL is its full TTL, run down by no more than the slack."""
    pttl = await redis.pttl(key)
    assert ttl_s * MS_PER_S - slack_ms < pttl <= ttl_s * MS_PER_S


@pytest_asyncio.fixture
async def started(monkeypatch):
    """Clean module state, a shared fake Redis, and a subprocess that runs until released.

    Async so the teardown runs on the test's own loop: releasing the gate wakes waiters of that loop."""
    redis = fakeredis.FakeAsyncRedis(server=fakeredis.FakeServer(), decode_responses=True)  # the production default
    monkeypatch.setattr(index_dedup, "_redis", AsyncMock(return_value=redis))
    monkeypatch.setattr(index_dedup, "_running", {})
    monkeypatch.setattr(index_dedup, "_local_only", {})
    monkeypatch.setattr(index_dedup, "_local_tasks", {})
    monkeypatch.setattr(index_dedup, "_keepalives", {})
    states = {}  # task id -> the task state Redis holds; absent = not saved yet
    monkeypatch.setattr(progress_tracker, "_load_task_from_redis", AsyncMock(side_effect=states.get))
    monkeypatch.setattr(progress_tracker, "get_async_redis_client", AsyncMock(return_value=redis))
    monkeypatch.setattr(reservation, "get_async_redis_client", AsyncMock(return_value=redis))
    monkeypatch.setattr(indexing, "_current_indexing_task_id", None)
    monkeypatch.setattr(indexing, "_active_tasks", {})
    indexing._index_queue.clear()
    monkeypatch.setattr(indexing, "_persist_queue_entry", AsyncMock(wraps=progress_tracker._persist_queue_entry))
    monkeypatch.setattr(indexing, "_pop_queue_entry_redis", AsyncMock(wraps=reservation.pop_queue_entry_redis))
    gate, launched = asyncio.Event(), []

    async def fake_run(task_id, root_path, source_id=None):
        launched.append((task_id, source_id))
        await gate.wait()

    monkeypatch.setattr(indexing, "_run_indexing_subprocess", fake_run)
    yield type("S", (), {"redis": redis, "gate": gate, "launched": launched, "states": states})
    gate.set()
    for beat in list(index_dedup._keepalives.values()):
        beat.cancel()
    await redis.aclose()
    indexing._index_queue.clear()
    for task in _FAKE_TASKS:
        task.cancel()
    _FAKE_TASKS.clear()


async def _first_run(source_id="atlas", root_path="/clone/atlas"):
    return await indexing.start_or_queue_index(source_id, root_path)


@pytest.mark.asyncio
async def test_duplicate_of_running_source_starts_and_queues_nothing(started):
    first = await _first_run()
    again = await indexing.start_or_queue_index("atlas", "/clone/atlas")
    await asyncio.sleep(0)
    assert first["status"] == "started"
    assert (again["status"], again["task_id"]) == ("already_running", first["task_id"])
    assert len(started.launched) == 1 and not indexing._index_queue


@pytest.mark.asyncio
async def test_duplicate_of_running_root_path_without_source_id(started):
    first = await _first_run(None, "/dev/tree")
    again = await indexing.start_or_queue_index(None, "/dev/tree")
    assert (again["status"], again["task_id"]) == ("already_running", first["task_id"])
    assert not indexing._index_queue


@pytest.mark.asyncio
async def test_running_job_held_by_another_worker_is_followed_not_restarted(started):
    await started.redis.set(f"{index_dedup._RUN_PREFIX}source:atlas", "task-from-worker-b")
    answer = await indexing.start_or_queue_index("atlas", "/clone/atlas")
    assert (answer["status"], answer["task_id"]) == ("already_running", "task-from-worker-b")
    assert not started.launched and not indexing._index_queue


@pytest.mark.asyncio
async def test_duplicate_of_queued_source_returns_its_position_and_appends_nothing(started):
    await _first_run("atlas", "/clone/atlas")
    await indexing.start_or_queue_index("borealis", "/clone/borealis")
    await indexing.start_or_queue_index("cirrus", "/clone/cirrus")
    again = await indexing.start_or_queue_index("cirrus", "/clone/cirrus")
    assert (again["status"], again["position"]) == ("queued", 2)
    assert [e["source_id"] for e in indexing._index_queue] == ["borealis", "cirrus"]
    assert indexing._persist_queue_entry.await_count == 2


@pytest.mark.asyncio
async def test_a_different_source_still_queues(started):
    await _first_run("atlas", "/clone/atlas")
    other = await indexing.start_or_queue_index("borealis", "/clone/borealis")
    assert (other["status"], other["position"]) == ("queued", 1)
    assert [e["source_id"] for e in indexing._index_queue] == ["borealis"]


@pytest.mark.asyncio
async def test_finishing_a_job_starts_the_next_and_frees_the_source(started):
    await _first_run("atlas", "/clone/atlas")
    await indexing.start_or_queue_index("borealis", "/clone/borealis")
    started.gate.set()
    for _ in range(20):
        await asyncio.sleep(0)
    assert [s for _, s in started.launched] == ["atlas", "borealis"]
    assert not indexing._index_queue
    assert not await started.redis.exists(f"{index_dedup._RUN_PREFIX}source:atlas")


@pytest.mark.asyncio
async def test_start_next_drops_a_queued_entry_for_a_running_source(started):
    await started.redis.set(f"{index_dedup._RUN_PREFIX}source:atlas", "task-from-worker-b")
    atlas, borealis = {"source_id": "atlas", "root_path": "/clone/atlas"}, {"source_id": "borealis", "root_path": "/b"}
    await _queue_both(started.redis, [atlas, borealis])
    await indexing._start_next_queued_job()
    await asyncio.sleep(0)
    assert [s for _, s in started.launched] == ["borealis"]
    assert not indexing._index_queue


async def _seed_queue(redis, entries):
    await redis.delete(progress_tracker._QUEUE_REDIS_KEY)
    await redis.rpush(progress_tracker._QUEUE_REDIS_KEY, *[json.dumps(e, default=str) for e in entries])


async def _shared(redis):
    items = await redis.lrange(progress_tracker._QUEUE_REDIS_KEY, 0, -1)
    return [index_dedup.entry_key(json.loads(raw)) for raw in items]


async def _shared_is(redis, keys) -> bool:
    return await _shared(redis) == keys


async def _claim_gone(redis, key) -> bool:
    return not await redis.exists(f"{index_dedup._RUN_PREFIX}{key}")


@pytest.mark.asyncio
async def test_restore_from_redis_drops_duplicates_and_running_sources(started):
    await _seed_queue(
        started.redis,
        [
            {"source_id": "atlas", "root_path": "/clone/atlas"},
            {"source_id": "borealis", "root_path": "/clone/borealis"},
            {"source_id": "borealis", "root_path": "/clone/borealis"},
            {"source_id": None, "root_path": "/dev/tree"},
            {"source_id": None, "root_path": "/dev/tree"},
        ],
    )
    await started.redis.set(f"{index_dedup._RUN_PREFIX}source:atlas", "task-from-worker-b")
    queue = indexing._index_queue
    count = await progress_tracker.recover_index_queue_into(asyncio.Lock(), queue)
    assert count == 2
    assert [index_dedup.entry_key(e) for e in queue] == ["source:borealis", "path:/dev/tree"]
    assert await _shared(started.redis) == ["source:borealis", "path:/dev/tree"]


def _state(status, age_s):
    stamp = (datetime.now(tz=timezone.utc) - timedelta(seconds=age_s)).isoformat()
    return {"status": status, "updated_at": stamp}


@pytest.mark.asyncio
@pytest.mark.parametrize("dead_state", [_state("running", 10_000), _state("failed", 0)])
async def test_a_claim_held_with_no_live_task_lets_a_new_start_succeed(started, dead_state):
    claim = f"{index_dedup._RUN_PREFIX}source:atlas"
    await started.redis.set(claim, "task-of-a-dead-worker")
    started.states["task-of-a-dead-worker"] = dead_state
    answer = await indexing.start_or_queue_index("atlas", "/clone/atlas")
    assert answer["status"] == "started"
    assert await started.redis.get(claim) == answer["task_id"]


@pytest.mark.asyncio
async def test_a_recent_running_state_keeps_its_claim(started):
    await started.redis.set(f"{index_dedup._RUN_PREFIX}source:atlas", "task-of-worker-b")
    started.states["task-of-worker-b"] = _state("running", 1)
    answer = await indexing.start_or_queue_index("atlas", "/clone/atlas")
    assert (answer["status"], answer["task_id"]) == ("already_running", "task-of-worker-b")


@pytest.mark.asyncio
async def test_restart_recovery_keeps_queued_work_when_the_claim_is_stale(started):
    await started.redis.set(f"{index_dedup._RUN_PREFIX}source:atlas", "task-before-restart")
    started.states["task-before-restart"] = _state("running", 10_000)
    await _seed_queue(started.redis, [{"source_id": "atlas", "root_path": "/clone/atlas"}])
    count = await progress_tracker.recover_index_queue_into(asyncio.Lock(), indexing._index_queue)
    assert count == 1 and [e["source_id"] for e in indexing._index_queue] == ["atlas"]
    assert await _shared(started.redis) == ["source:atlas"]


@pytest.mark.asyncio
async def test_a_holder_that_expired_between_the_set_and_the_read_is_retried(started, monkeypatch):
    real_eval, calls = started.redis.eval, []

    async def eval_once_lost(script, numkeys, *args):
        calls.append(script)
        return 0 if len(calls) == 1 else await real_eval(script, numkeys, *args)

    monkeypatch.setattr(started.redis, "eval", eval_once_lost)
    assert await index_dedup.claim_run("source:atlas", "t-new") is None
    assert await started.redis.get(f"{index_dedup._RUN_PREFIX}source:atlas") == "t-new"


@pytest.mark.asyncio
async def test_a_launch_that_raises_gives_the_claim_back(started, monkeypatch):
    monkeypatch.setattr(indexing, "start_keepalive", MagicMock(side_effect=RuntimeError("boom")))
    with pytest.raises(RuntimeError):
        await indexing.start_or_queue_index("atlas", "/clone/atlas")
    assert indexing.current_indexing_task_id() is None and not indexing._active_tasks
    assert not await started.redis.exists(f"{index_dedup._RUN_PREFIX}source:atlas")
    assert "source:atlas" not in index_dedup._running


@pytest.mark.asyncio
async def test_index_queue_reports_the_running_job_through_the_live_getter(monkeypatch):
    task = MagicMock()
    task.done.return_value = False
    monkeypatch.setattr(indexing, "_current_indexing_task_id", "t1")
    monkeypatch.setattr(queue, "_active_tasks", {"t1": task})
    monkeypatch.setattr(queue, "_build_running_info", lambda task_id: {"task_id": task_id})
    monkeypatch.setattr(queue, "_load_queue_from_redis", AsyncMock(return_value=[]))
    body = json.loads((await queue.get_index_queue()).body)
    assert body["running"] == {"task_id": "t1"}


@pytest.mark.asyncio
async def test_redis_down_warns_once_per_call_naming_the_key(monkeypatch, caplog):
    monkeypatch.setattr(index_dedup, "get_async_redis_client", AsyncMock(return_value=None))
    monkeypatch.setattr(index_dedup, "_running", {})
    with caplog.at_level(logging.WARNING):
        await index_dedup.running_task_for("source:atlas")
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "source:atlas" in text and "per-process dedup only, cross-worker duplicates possible" in text


_FAKE_TASKS: list[asyncio.Task] = []


def _fake_task():
    task = asyncio.get_running_loop().create_task(asyncio.Event().wait())
    _FAKE_TASKS.append(task)  # the ``started`` fixture cancels it at teardown
    return task


async def wait_until(condition, timeout=5.0):
    """Wait for ``condition()`` (a plain value or an awaitable) to hold, bounded: a miss times out, never sleeps."""

    async def _holds():
        result = condition()
        return await result if inspect.isawaitable(result) else result

    async def _spin():
        while not await _holds():
            await asyncio.sleep(0.005)

    await asyncio.wait_for(_spin(), timeout)


@pytest.mark.asyncio
async def test_the_keepalive_refreshes_the_claim_ttl_and_stamps_a_beat_not_the_state(started, monkeypatch):
    monkeypatch.setattr(index_dedup, "KEEPALIVE_INTERVAL_S", 0.01)
    monkeypatch.setattr(index_dedup, "INDEX_CLAIM_TTL_S", 100)
    claim, beat = f"{index_dedup._RUN_PREFIX}source:atlas", f"{index_dedup._BEAT_PREFIX}t1"
    task_key = f"{progress_tracker._TASK_REDIS_PREFIX}t1"
    child_state = json.dumps({"status": "running", "progress": {"current": 7}})  # the subprocess's own record
    await started.redis.set(task_key, child_state)
    stale = {"status": "running", "progress": {"current": 1}}  # the supervisor's own, different view
    monkeypatch.setitem(indexing.indexing_tasks, "t1", stale)
    written = []
    real_set = started.redis.set
    monkeypatch.setattr(started.redis, "set", lambda key, *a, **kw: (written.append(key), real_set(key, *a, **kw))[1])
    await started.redis.set(claim, "t1", nx=True, ex=SHORT_TTL_S)
    await started.redis.pexpire(claim, ONE_SECOND_MS)  # 1s left of the original 5
    job = _fake_task()
    index_dedup.start_keepalive("source:atlas", "t1", job)

    async def renewed():
        return await started.redis.pttl(claim) > index_dedup.INDEX_CLAIM_TTL_S * MS_PER_S - RENEW_SLACK_MS

    await wait_until(renewed)
    await _assert_ttl_just_set(started.redis, claim, index_dedup.INDEX_CLAIM_TTL_S)
    assert 0 < await started.redis.ttl(beat) <= index_dedup.INDEX_CLAIM_TTL_S  # the beat has its own claim-TTL lease
    assert await started.redis.get(task_key) == child_state and task_key not in written  # a renewal never writes it


@pytest.mark.asyncio
async def test_a_second_worker_never_claims_a_source_the_first_holds(started, monkeypatch):
    assert await index_dedup.claim_run("source:atlas", "t-a") is None
    monkeypatch.setattr(index_dedup, "_running", {})  # worker B: its own process-local state, the same Redis
    monkeypatch.setattr(index_dedup, "_local_tasks", {})
    assert await index_dedup.claim_run("source:atlas", "t-b") == "t-a"
    assert "source:atlas" not in index_dedup._running
    assert await started.redis.get(f"{index_dedup._RUN_PREFIX}source:atlas") == "t-a"


@pytest.mark.asyncio
async def test_a_won_claim_writes_the_last_owner_with_its_ttl(started):
    assert await index_dedup.claim_run("source:atlas", "t1") is None
    last = f"{index_dedup._LAST_PREFIX}source:atlas"
    assert await started.redis.get(last) == "t1"
    await _assert_ttl_just_set(started.redis, last, index_dedup.INDEX_LAST_OWNER_TTL_S, LAST_OWNER_SLACK_MS)
    assert index_dedup.INDEX_LAST_OWNER_TTL_S > 10 * index_dedup.INDEX_CLAIM_TTL_S  # outlives any claim lapse


@pytest.mark.asyncio
async def test_the_claim_and_its_last_owner_are_one_script_and_a_failure_warns_naming_the_key(
    started, monkeypatch, caplog
):
    sets = []
    real_set = started.redis.set
    monkeypatch.setattr(started.redis, "set", lambda key, *a, **kw: (sets.append(key), real_set(key, *a, **kw))[1])
    assert await index_dedup._try_set("source:atlas", "t1") is True
    assert sets == []  # no separate write a paused claimer could land after a later owner's (#22435)
    monkeypatch.setattr(started.redis, "eval", AsyncMock(side_effect=ConnectionError("boom")))
    with caplog.at_level(logging.WARNING):
        assert await index_dedup._try_set("source:borealis", "t2") == index_dedup.CONTENDED  # refused, never "won"
    assert "source:borealis" in " ".join(r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_a_contended_set_with_no_holder_to_name_is_never_a_claim(started, monkeypatch):
    monkeypatch.setattr(started.redis, "eval", AsyncMock(return_value=0))
    assert await index_dedup.claim_run("source:atlas", "t-b") == index_dedup.CONTENDED
    assert "source:atlas" not in index_dedup._running
    monkeypatch.setattr(indexing, "INDEX_CONTENDED_RETRY_S", 0)
    answer = await indexing.start_or_queue_index("atlas", "/clone/atlas")
    assert (answer["status"], answer["task_id"]) == ("contended", None) and not started.launched


@pytest.mark.asyncio
async def test_redis_disabled_by_config_still_claims_in_process(started, monkeypatch):
    monkeypatch.setattr(index_dedup, "_redis", AsyncMock(return_value=None))
    monkeypatch.setattr(index_dedup.config.redis, "enabled", False)
    assert await index_dedup.claim_run("source:atlas", "t1") is None
    assert await index_dedup.claim_run("source:atlas", "t2") == "t1"


@pytest.mark.asyncio
async def test_a_request_during_a_held_mark_is_contended_not_queued_and_makes_no_entry(started, monkeypatch):
    monkeypatch.setattr(indexing, "INDEX_CONTENDED_RETRY_S", 0)
    await _first_run("atlas", "/clone/atlas")
    await started.redis.set(f"{index_dedup._QUEUED_PREFIX}source:borealis", "other-workers-token")
    answer = await indexing.start_or_queue_index("borealis", "/clone/borealis")
    assert (answer["status"], answer["task_id"]) == ("contended", None) and not indexing._index_queue
    indexing._persist_queue_entry.assert_not_awaited()
    assert await started.redis.get(f"{index_dedup._QUEUED_PREFIX}source:borealis") == "other-workers-token"  # kept


@pytest.mark.asyncio
async def test_the_enqueue_mark_is_released_by_its_owner_and_lapses_by_ttl(started):
    await _first_run("atlas", "/clone/atlas")
    await indexing.start_or_queue_index("borealis", "/clone/borealis")
    mark = f"{index_dedup._QUEUED_PREFIX}source:borealis"
    assert not await started.redis.exists(mark)
    token = await index_dedup.claim_admission("source:cirrus")
    cirrus = f"{index_dedup._QUEUED_PREFIX}source:cirrus"
    assert token and await started.redis.exists(cirrus)
    await _assert_ttl_just_set(started.redis, cirrus, index_dedup.INDEX_ENQUEUE_MARK_TTL_S)  # it lapses by its TTL
    await started.redis.pexpire(cirrus, LAPSE_MS)

    async def lapsed():
        return not await started.redis.exists(cirrus)

    await wait_until(lapsed)


async def _queue_both(redis, entries):
    """The same entries queued in this worker's memory and pushed to the shared list."""
    for entry in entries:
        indexing._index_queue.append(entry)
        await progress_tracker._persist_queue_entry(entry)


@pytest.mark.asyncio
async def test_dequeue_drops_later_entries_of_the_source_that_starts(started):
    borealis = {"source_id": "borealis", "root_path": "/clone/borealis"}
    cirrus = {"source_id": "cirrus", "root_path": "/clone/cirrus"}
    await _queue_both(started.redis, [borealis, cirrus, dict(borealis)])
    await indexing._start_next_queued_job()
    await asyncio.sleep(0)
    assert [s for _, s in started.launched] == ["borealis"]
    assert [e["source_id"] for e in indexing._index_queue] == ["cirrus"]
    assert await _shared(started.redis) == ["source:cirrus"]


@pytest.mark.asyncio
async def test_a_purge_keeps_another_workers_entries_in_the_shared_queue(started):
    borealis = {"source_id": "borealis", "root_path": "/clone/borealis"}
    foreign = {"source_id": "delta", "root_path": "/clone/delta"}  # only another worker holds this one
    await _queue_both(started.redis, [borealis])
    await progress_tracker._persist_queue_entry(foreign)
    await progress_tracker._persist_queue_entry(dict(borealis))  # a duplicate of the source that starts
    await indexing._start_next_queued_job()
    await asyncio.sleep(0)
    assert await _shared(started.redis) == ["source:delta"]


@pytest.mark.asyncio
async def test_a_pop_removes_this_workers_entry_by_value_not_another_workers_head(started):
    foreign_head = {"source_id": "delta", "root_path": "/clone/delta"}
    mine = {"source_id": "borealis", "root_path": "/clone/borealis"}
    await progress_tracker._persist_queue_entry(foreign_head)
    await _queue_both(started.redis, [mine])
    await indexing._start_next_queued_job()
    await asyncio.sleep(0)
    assert await _shared(started.redis) == ["source:delta"]


@pytest.mark.asyncio
async def test_a_contended_claim_answers_with_the_holder_once_it_appears(started, monkeypatch):
    monkeypatch.setattr(index_dedup, "INDEX_CONTENDED_RETRY_S", 0)
    monkeypatch.setattr(indexing, "INDEX_CONTENDED_RETRY_S", 0)
    monkeypatch.setattr(indexing, "claim_run", AsyncMock(return_value=index_dedup.CONTENDED))
    reads = iter([None, "task-of-worker-b"])  # absent at the admission check, named at the re-read
    monkeypatch.setattr(indexing, "running_task_for", AsyncMock(side_effect=lambda _key: next(reads)))
    answer = await indexing.start_or_queue_index("atlas", "/clone/atlas")
    assert (answer["status"], answer["task_id"]) == ("already_running", "task-of-worker-b")


@pytest.mark.asyncio
async def test_a_contended_claim_with_no_holder_answers_contended(started, monkeypatch):
    monkeypatch.setattr(indexing, "INDEX_CONTENDED_RETRY_S", 0)
    monkeypatch.setattr(indexing, "claim_run", AsyncMock(return_value=index_dedup.CONTENDED))
    monkeypatch.setattr(indexing, "running_task_for", AsyncMock(return_value=None))
    answer = await indexing.start_or_queue_index("atlas", "/clone/atlas")
    assert (answer["status"], answer["task_id"]) == ("contended", None) and not started.launched


@pytest.mark.asyncio
async def test_a_launch_failure_requeues_the_entry_and_the_next_one_starts(started, monkeypatch, caplog):
    launch = AsyncMock(side_effect=[RuntimeError("boom"), None])
    monkeypatch.setattr(indexing, "_launch_job", launch)
    borealis, cirrus = {"source_id": "borealis", "root_path": "/b"}, {"source_id": "cirrus", "root_path": "/c"}
    await _queue_both(started.redis, [borealis, cirrus])
    with caplog.at_level(logging.WARNING):
        await indexing._start_next_queued_job()
    assert launch.await_count == 2
    assert [e["source_id"] for e in indexing._index_queue] == ["borealis"]
    assert await _shared(started.redis) == ["source:borealis"]  # the failed entry is back in Redis too
    assert "source:borealis" in " ".join(r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_refresh_after_expiry_reclaims_the_source(started):
    claim = f"{index_dedup._RUN_PREFIX}source:atlas"
    last = f"{index_dedup._LAST_PREFIX}source:atlas"
    await started.redis.set(claim, "t1", nx=True, ex=SHORT_TTL_S)
    await started.redis.set(last, "t1", ex=index_dedup.INDEX_LAST_OWNER_TTL_S)  # what the acquire script records
    await started.redis.delete(claim)  # the claim lapsed; the last-owner mark is still there
    await index_dedup.refresh_run("source:atlas", "t1")
    assert await started.redis.get(claim) == "t1"
    await _assert_ttl_just_set(started.redis, last, index_dedup.INDEX_LAST_OWNER_TTL_S, LAST_OWNER_SLACK_MS)  # revived


@pytest.mark.asyncio
async def test_refresh_after_another_worker_took_over_names_the_holder(started, caplog):
    claim = f"{index_dedup._RUN_PREFIX}source:atlas"
    await started.redis.set(claim, "t-other")
    with caplog.at_level(logging.WARNING):
        await index_dedup.refresh_run("source:atlas", "t1")
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "source:atlas" in text and "t-other" in text
    assert await started.redis.get(claim) == "t-other"


_SOURCE_IDS = ["atlas", "", None, "<missing>", 5, 0]
_ROOT_PATHS = ["/p", None, "<missing>"]


@pytest.mark.asyncio
@pytest.mark.parametrize("source_id", _SOURCE_IDS, ids=repr)
@pytest.mark.parametrize("root_path", _ROOT_PATHS, ids=repr)
async def test_the_scripts_key_is_the_python_entry_key(started, source_id, root_path):
    """The real script removes exactly the entries whose Python ``entry_key`` it is asked for."""
    entry = {k: v for k, v in (("source_id", source_id), ("root_path", root_path)) if v != "<missing>"}
    await _seed_queue(started.redis, [entry])
    await progress_tracker._remove_queue_key_redis(index_dedup.entry_key(entry))
    assert await _shared(started.redis) == []


@pytest.mark.asyncio
async def test_a_null_root_path_entry_is_removed_and_a_non_json_item_is_kept(started):
    nameless = {"source_id": None, "root_path": None}
    kept = json.dumps({"source_id": "borealis", "root_path": "/clone/borealis"})
    await started.redis.rpush(progress_tracker._QUEUE_REDIS_KEY, json.dumps(nameless), "not json", kept)
    await progress_tracker._remove_queue_key_redis(index_dedup.entry_key(nameless))
    assert await started.redis.lrange(progress_tracker._QUEUE_REDIS_KEY, 0, -1) == ["not json", kept]
