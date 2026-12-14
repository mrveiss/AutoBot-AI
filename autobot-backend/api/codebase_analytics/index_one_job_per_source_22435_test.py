# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One index job per source: no duplicate run, no duplicate queue entry (#22435)."""

import asyncio
import json
import logging
import os
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from api.codebase_analytics import index_dedup, progress_tracker
from api.codebase_analytics.endpoints import indexing, queue
from constants.path_constants import PATH

SHORT_TTL_S = 5  # a claim written with this TTL, before the clock moves


def _lua_truthy(value):
    return not (value is None or value is False or value == 0 or value == "" or value == [] or value == {})


def _lua_str(value):
    """What the script's py_str gives: null/missing -> 'None', integral numbers as %d, booleans as Python."""
    if value is None:
        return "None"
    if isinstance(value, bool):
        return "True" if value else "False"
    if isinstance(value, (int, float)):
        return "%d" % value if float(value) == int(value) else repr(float(value))
    return value if isinstance(value, str) else ""


def lua_key(raw):
    """The script's key for a queue item, written from its rules and not from entry_key; None = skipped (pcall)."""
    try:
        entry = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(entry, dict):
        return None
    if _lua_truthy(entry.get("source_id")):
        return "source:" + _lua_str(entry["source_id"])
    if _lua_truthy(entry.get("root_path")):
        return "path:" + _lua_str(entry["root_path"])
    return "path:" + str(PATH.PROJECT_ROOT)


def _remove_one(items, value):
    items.remove(value)
    return 1


class FakeRedis:
    """The Redis calls index_dedup makes: SET NX with a TTL on a settable clock, owner-checked delete and expire."""

    def __init__(self):
        self.data = {}
        self.expires = {}  # key -> clock time it lapses; absent = never
        self.now = 0.0
        self.lists = {}

    def _live(self):
        for key in [k for k, t in self.expires.items() if t <= self.now]:
            self.data.pop(key, None)
            del self.expires[key]

    async def set(self, key, value, nx=False, ex=None):
        self._live()
        if nx and key in self.data:
            return None
        self.data[key] = value
        if ex:
            self.expires[key] = self.now + ex
        return True

    async def get(self, key):
        self._live()
        return self.data.get(key)

    async def delete(self, key):
        self._live()
        self.expires.pop(key, None)
        return int(self.data.pop(key, None) is not None)

    async def rpush(self, key, value):
        self.lists.setdefault(key, []).append(value)

    async def lrange(self, key, _start, _stop):
        return list(self.lists.get(key, []))

    async def lrem(self, key, _count, value):
        items = self.lists.get(key, [])
        if value in items:
            items.remove(value)
            return 1
        return 0

    async def lpop(self, key):
        items = self.lists.get(key, [])
        return items.pop(0) if items else None

    def _remove_by_key(self, key, source_key, mode):
        removed, seen = 0, False
        for raw in list(self.lists.get(key, [])):
            if lua_key(raw) == source_key:
                if mode == "all" or seen:
                    removed += _remove_one(self.lists[key], raw)
                seen = True
        return removed

    async def eval(self, script, _numkeys, key, token, *args):
        self._live()
        if "cjson" in script:  # the shared-queue filter: only this source's entries go
            return self._remove_by_key(key, token, args[0])
        if self.data.get(key) != token:
            return 0
        if "expire" in script:
            self.expires[key] = self.now + int(args[0])
            return 1
        return await self.delete(key)


@pytest.fixture
def started(monkeypatch):
    """Clean module state, a shared fake Redis, and a subprocess that runs until released."""
    redis = FakeRedis()
    monkeypatch.setattr(index_dedup, "_redis", AsyncMock(return_value=redis))
    monkeypatch.setattr(index_dedup, "_running", {})
    monkeypatch.setattr(index_dedup, "_local_tasks", {})
    monkeypatch.setattr(index_dedup, "_keepalives", {})
    states = {}  # task id -> the task state Redis holds; absent = not saved yet
    monkeypatch.setattr(progress_tracker, "_load_task_from_redis", AsyncMock(side_effect=states.get))
    monkeypatch.setattr(progress_tracker, "get_async_redis_client", AsyncMock(return_value=redis))
    monkeypatch.setattr(indexing, "_current_indexing_task_id", None)
    monkeypatch.setattr(indexing, "_active_tasks", {})
    indexing._index_queue.clear()
    monkeypatch.setattr(indexing, "_persist_queue_entry", AsyncMock(wraps=progress_tracker._persist_queue_entry))
    monkeypatch.setattr(indexing, "_pop_queue_entry_redis", AsyncMock(wraps=progress_tracker._pop_queue_entry_redis))
    gate, launched = asyncio.Event(), []

    async def fake_run(task_id, root_path, source_id=None):
        launched.append((task_id, source_id))
        await gate.wait()

    monkeypatch.setattr(indexing, "_run_indexing_subprocess", fake_run)
    yield type("S", (), {"redis": redis, "gate": gate, "launched": launched, "states": states})
    gate.set()
    for beat in list(index_dedup._keepalives.values()):
        beat.cancel()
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
    started.redis.data[f"{index_dedup._RUN_PREFIX}source:atlas"] = "task-from-worker-b"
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
    assert f"{index_dedup._RUN_PREFIX}source:atlas" not in started.redis.data


@pytest.mark.asyncio
async def test_start_next_drops_a_queued_entry_for_a_running_source(started):
    started.redis.data[f"{index_dedup._RUN_PREFIX}source:atlas"] = "task-from-worker-b"
    indexing._index_queue.extend(
        [
            {"source_id": "atlas", "root_path": "/clone/atlas"},
            {"source_id": "borealis", "root_path": "/clone/borealis"},
        ]
    )
    await indexing._start_next_queued_job()
    await asyncio.sleep(0)
    assert [s for _, s in started.launched] == ["borealis"]
    assert not indexing._index_queue


def _seed_queue(redis, entries):
    redis.lists[progress_tracker._QUEUE_REDIS_KEY] = [json.dumps(e, default=str) for e in entries]


def _shared(redis):
    return [index_dedup.entry_key(json.loads(raw)) for raw in redis.lists.get(progress_tracker._QUEUE_REDIS_KEY, [])]


@pytest.mark.asyncio
async def test_restore_from_redis_drops_duplicates_and_running_sources(started):
    _seed_queue(
        started.redis,
        [
            {"source_id": "atlas", "root_path": "/clone/atlas"},
            {"source_id": "borealis", "root_path": "/clone/borealis"},
            {"source_id": "borealis", "root_path": "/clone/borealis"},
            {"source_id": None, "root_path": "/dev/tree"},
            {"source_id": None, "root_path": "/dev/tree"},
        ],
    )
    started.redis.data[f"{index_dedup._RUN_PREFIX}source:atlas"] = "task-from-worker-b"
    queue = indexing._index_queue
    count = await progress_tracker.recover_index_queue_into(asyncio.Lock(), queue)
    assert count == 2
    assert [index_dedup.entry_key(e) for e in queue] == ["source:borealis", "path:/dev/tree"]
    assert _shared(started.redis) == ["source:borealis", "path:/dev/tree"]


def _state(status, age_s):
    stamp = (datetime.now(tz=timezone.utc) - timedelta(seconds=age_s)).isoformat()
    return {"status": status, "updated_at": stamp}


@pytest.mark.asyncio
@pytest.mark.parametrize("dead_state", [_state("running", 10_000), _state("failed", 0)])
async def test_a_claim_held_with_no_live_task_lets_a_new_start_succeed(started, dead_state):
    claim = f"{index_dedup._RUN_PREFIX}source:atlas"
    started.redis.data[claim] = "task-of-a-dead-worker"
    started.states["task-of-a-dead-worker"] = dead_state
    answer = await indexing.start_or_queue_index("atlas", "/clone/atlas")
    assert answer["status"] == "started"
    assert started.redis.data[claim] == answer["task_id"]


@pytest.mark.asyncio
async def test_a_recent_running_state_keeps_its_claim(started):
    started.redis.data[f"{index_dedup._RUN_PREFIX}source:atlas"] = "task-of-worker-b"
    started.states["task-of-worker-b"] = _state("running", 1)
    answer = await indexing.start_or_queue_index("atlas", "/clone/atlas")
    assert (answer["status"], answer["task_id"]) == ("already_running", "task-of-worker-b")


@pytest.mark.asyncio
async def test_restart_recovery_keeps_queued_work_when_the_claim_is_stale(started):
    started.redis.data[f"{index_dedup._RUN_PREFIX}source:atlas"] = "task-before-restart"
    started.states["task-before-restart"] = _state("running", 10_000)
    _seed_queue(started.redis, [{"source_id": "atlas", "root_path": "/clone/atlas"}])
    count = await progress_tracker.recover_index_queue_into(asyncio.Lock(), indexing._index_queue)
    assert count == 1 and [e["source_id"] for e in indexing._index_queue] == ["atlas"]
    assert _shared(started.redis) == ["source:atlas"]


@pytest.mark.asyncio
async def test_a_holder_that_expired_between_the_set_and_the_read_is_retried(started, monkeypatch):
    real_set, calls = started.redis.set, []

    async def set_once_lost(key, value, nx=False, ex=None):
        calls.append(key)
        return None if len(calls) == 1 else await real_set(key, value, nx=nx, ex=ex)

    monkeypatch.setattr(started.redis, "set", set_once_lost)
    assert await index_dedup.claim_run("source:atlas", "t-new") is None
    assert started.redis.data[f"{index_dedup._RUN_PREFIX}source:atlas"] == "t-new"


@pytest.mark.asyncio
async def test_a_launch_that_raises_gives_the_claim_back(started, monkeypatch):
    monkeypatch.setattr(indexing, "start_keepalive", MagicMock(side_effect=RuntimeError("boom")))
    with pytest.raises(RuntimeError):
        await indexing.start_or_queue_index("atlas", "/clone/atlas")
    assert indexing.current_indexing_task_id() is None and not indexing._active_tasks
    assert f"{index_dedup._RUN_PREFIX}source:atlas" not in started.redis.data
    assert "source:atlas" not in index_dedup._running


@pytest.mark.asyncio
async def test_index_queue_reports_the_running_job_through_the_live_getter(monkeypatch):
    task = MagicMock()
    task.done.return_value = False
    monkeypatch.setattr(indexing, "_current_indexing_task_id", "t1")
    monkeypatch.setattr(queue, "_active_tasks", {"t1": task})
    monkeypatch.setattr(queue, "_build_running_info", lambda task_id: {"task_id": task_id})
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
    """Wait for ``condition()`` to hold, bounded: a miss fails the test with a timeout instead of passing a sleep."""

    async def _spin():
        while not condition():
            await asyncio.sleep(0.005)

    await asyncio.wait_for(_spin(), timeout)


@pytest.mark.asyncio
async def test_the_keepalive_refreshes_the_claim_ttl_and_stamps_a_beat_not_the_state(started, monkeypatch):
    monkeypatch.setattr(index_dedup, "KEEPALIVE_INTERVAL_S", 0.01)
    monkeypatch.setattr(index_dedup, "INDEX_CLAIM_TTL_S", 100)
    claim = f"{index_dedup._RUN_PREFIX}source:atlas"
    await started.redis.set(claim, "t1", nx=True, ex=SHORT_TTL_S)
    started.redis.now = 4.0  # 1s left of the original 5
    job = _fake_task()
    index_dedup.start_keepalive("source:atlas", "t1", job)
    beat = f"{index_dedup._BEAT_PREFIX}t1"
    await wait_until(lambda: started.redis.expires.get(claim) == 104.0 and beat in started.redis.expires)
    assert beat in started.redis.expires  # the sign of life; the child's task state is untouched


@pytest.mark.asyncio
async def test_a_second_worker_never_claims_a_source_the_first_holds(started, monkeypatch):
    assert await index_dedup.claim_run("source:atlas", "t-a") is None
    monkeypatch.setattr(index_dedup, "_running", {})  # worker B: its own process-local state, the same Redis
    monkeypatch.setattr(index_dedup, "_local_tasks", {})
    assert await index_dedup.claim_run("source:atlas", "t-b") == "t-a"
    assert "source:atlas" not in index_dedup._running
    assert started.redis.data[f"{index_dedup._RUN_PREFIX}source:atlas"] == "t-a"


@pytest.mark.asyncio
async def test_a_contended_set_with_no_holder_to_name_is_never_a_claim(started, monkeypatch):
    monkeypatch.setattr(started.redis, "set", AsyncMock(return_value=None))
    assert await index_dedup.claim_run("source:atlas", "t-b") == index_dedup.CONTENDED
    assert "source:atlas" not in index_dedup._running
    monkeypatch.setattr(indexing, "INDEX_CONTENDED_RETRY_S", 0)
    answer = await indexing.start_or_queue_index("atlas", "/clone/atlas")
    assert (answer["status"], answer["task_id"]) == ("contended", None) and not started.launched


@pytest.mark.asyncio
async def test_redis_unavailable_still_claims_in_process(started, monkeypatch):
    monkeypatch.setattr(index_dedup, "_redis", AsyncMock(return_value=None))
    assert await index_dedup.claim_run("source:atlas", "t1") is None
    assert await index_dedup.claim_run("source:atlas", "t2") == "t1"


@pytest.mark.asyncio
async def test_an_enqueue_during_a_held_mark_makes_no_second_entry(started):
    await _first_run("atlas", "/clone/atlas")
    started.redis.data[f"{index_dedup._QUEUED_PREFIX}source:borealis"] = "other-workers-token"
    answer = await indexing.start_or_queue_index("borealis", "/clone/borealis")
    assert answer["status"] == "queued" and not indexing._index_queue
    indexing._persist_queue_entry.assert_not_awaited()
    assert started.redis.data[f"{index_dedup._QUEUED_PREFIX}source:borealis"] == "other-workers-token"  # not deleted


@pytest.mark.asyncio
async def test_the_enqueue_mark_is_released_by_its_owner_and_lapses_by_ttl(started):
    await _first_run("atlas", "/clone/atlas")
    await indexing.start_or_queue_index("borealis", "/clone/borealis")
    mark = f"{index_dedup._QUEUED_PREFIX}source:borealis"
    assert mark not in started.redis.data
    token = await index_dedup.claim_queued("source:cirrus", [])
    assert token and f"{index_dedup._QUEUED_PREFIX}source:cirrus" in started.redis.data
    started.redis.now += index_dedup.INDEX_ENQUEUE_MARK_TTL_S + 1
    assert f"{index_dedup._QUEUED_PREFIX}source:cirrus" not in await _keys(started.redis)


async def _keys(redis):
    await redis.get("")  # expire on read
    return redis.data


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
    assert _shared(started.redis) == ["source:cirrus"]


@pytest.mark.asyncio
async def test_a_purge_keeps_another_workers_entries_in_the_shared_queue(started):
    borealis = {"source_id": "borealis", "root_path": "/clone/borealis"}
    foreign = {"source_id": "delta", "root_path": "/clone/delta"}  # only another worker holds this one
    await _queue_both(started.redis, [borealis])
    await progress_tracker._persist_queue_entry(foreign)
    await progress_tracker._persist_queue_entry(dict(borealis))  # a duplicate of the source that starts
    await indexing._start_next_queued_job()
    await asyncio.sleep(0)
    assert _shared(started.redis) == ["source:delta"]


@pytest.mark.asyncio
async def test_a_pop_removes_this_workers_entry_by_value_not_another_workers_head(started):
    foreign_head = {"source_id": "delta", "root_path": "/clone/delta"}
    mine = {"source_id": "borealis", "root_path": "/clone/borealis"}
    await progress_tracker._persist_queue_entry(foreign_head)
    await _queue_both(started.redis, [mine])
    await indexing._start_next_queued_job()
    await asyncio.sleep(0)
    assert _shared(started.redis) == ["source:delta"]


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
    indexing._index_queue.extend(
        [
            {"source_id": "borealis", "root_path": "/clone/borealis"},
            {"source_id": "cirrus", "root_path": "/clone/cirrus"},
        ]
    )
    with caplog.at_level(logging.WARNING):
        await indexing._start_next_queued_job()
    assert launch.await_count == 2
    assert [e["source_id"] for e in indexing._index_queue] == ["borealis"]
    indexing._persist_queue_entry.assert_awaited_once()
    assert "source:borealis" in " ".join(r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_refresh_after_expiry_reclaims_the_source(started):
    claim = f"{index_dedup._RUN_PREFIX}source:atlas"
    await started.redis.set(claim, "t1", nx=True, ex=SHORT_TTL_S)
    started.redis.now = 10.0
    await index_dedup.refresh_run("source:atlas", "t1")
    assert started.redis.data[claim] == "t1"


@pytest.mark.asyncio
async def test_refresh_after_another_worker_took_over_names_the_holder(started, caplog):
    claim = f"{index_dedup._RUN_PREFIX}source:atlas"
    started.redis.data[claim] = "t-other"
    with caplog.at_level(logging.WARNING):
        await index_dedup.refresh_run("source:atlas", "t1")
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "source:atlas" in text and "t-other" in text
    assert started.redis.data[claim] == "t-other"


_SOURCE_IDS = ["atlas", "", None, "<missing>", 5, 0]
_ROOT_PATHS = ["/p", None, "<missing>"]


@pytest.mark.parametrize("source_id", _SOURCE_IDS, ids=repr)
@pytest.mark.parametrize("root_path", _ROOT_PATHS, ids=repr)
def test_the_scripts_key_is_the_python_entry_key(source_id, root_path):
    entry = {k: v for k, v in (("source_id", source_id), ("root_path", root_path)) if v != "<missing>"}
    assert lua_key(json.dumps(entry)) == index_dedup.entry_key(entry)


@pytest.mark.asyncio
async def test_a_null_root_path_entry_is_removed_and_a_non_json_item_is_kept(started):
    nameless = {"source_id": None, "root_path": None}
    kept = json.dumps({"source_id": "borealis", "root_path": "/clone/borealis"})
    started.redis.lists[progress_tracker._QUEUE_REDIS_KEY] = [json.dumps(nameless), "not json", kept]
    await progress_tracker._remove_queue_key_redis(index_dedup.entry_key(nameless))
    assert started.redis.lists[progress_tracker._QUEUE_REDIS_KEY] == ["not json", kept]


@pytest.mark.asyncio
async def test_the_real_script_removes_what_python_keys_name():
    """Against a real Redis (the python-suite job's service container).

    Outside CI an unreachable Redis skips; in CI it fails naming where it looked, so green proves the script.
    """
    from redis.asyncio import Redis

    from autobot_shared.redis_management.endpoint import resolve_redis_endpoint

    endpoint = resolve_redis_endpoint()
    client = Redis(host=endpoint.host, port=endpoint.port, username=endpoint.username, password=endpoint.password)
    list_key = f"test:index_queue_script:{uuid.uuid4().hex}"
    try:
        await client.ping()
    except Exception as exc:
        where = f"{endpoint.host}:{endpoint.port}"
        assert not os.environ.get("CI"), f"CI has no Redis at {where} to run the queue script against: {exc}"
        pytest.skip(f"no Redis at {where} to run the script against: {exc}")
    entries = [
        {"source_id": None, "root_path": None},
        {"source_id": 5, "root_path": "/p"},
        {"source_id": "", "root_path": "/q"},
        {"root_path": "/q"},
        {"source_id": "atlas", "root_path": "/clone/atlas"},
    ]
    try:
        await client.rpush(list_key, "not json", *[json.dumps(e) for e in entries])
        for entry in entries[:4]:
            await client.eval(
                progress_tracker._REMOVE_BY_KEY_LUA,
                1,
                list_key,
                index_dedup.entry_key(entry),
                "all",
                str(PATH.PROJECT_ROOT),
            )
        left = [item.decode("utf-8") for item in await client.lrange(list_key, 0, -1)]
        assert left == ["not json", json.dumps(entries[4])]
    finally:
        await client.delete(list_key)
        await client.aclose()
