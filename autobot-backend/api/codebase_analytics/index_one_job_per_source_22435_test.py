# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One index job per source: no duplicate run, no duplicate queue entry (#22435)."""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from api.codebase_analytics import index_dedup, progress_tracker
from api.codebase_analytics.endpoints import indexing


class FakeRedis:
    """The Redis calls index_dedup makes, with SET NX semantics."""

    def __init__(self):
        self.data = {}

    async def set(self, key, value, nx=False, ex=None):
        if nx and key in self.data:
            return None
        self.data[key] = value
        return True

    async def get(self, key):
        return self.data.get(key)

    async def delete(self, key):
        return int(self.data.pop(key, None) is not None)

    async def eval(self, _script, _numkeys, key, task_id):
        if self.data.get(key) == task_id:
            del self.data[key]


@pytest.fixture
def started(monkeypatch):
    """Clean module state, a shared fake Redis, and a subprocess that runs until released."""
    redis = FakeRedis()
    monkeypatch.setattr(index_dedup, "_redis", AsyncMock(return_value=redis))
    monkeypatch.setattr(index_dedup, "_running", {})
    monkeypatch.setattr(index_dedup, "_queued", set())
    monkeypatch.setattr(indexing, "_current_indexing_task_id", None)
    monkeypatch.setattr(indexing, "_active_tasks", {})
    indexing._index_queue.clear()
    monkeypatch.setattr(indexing, "_persist_queue_entry", AsyncMock())
    monkeypatch.setattr(indexing, "_pop_queue_entry_redis", AsyncMock())
    gate, launched = asyncio.Event(), []

    async def fake_run(task_id, root_path, source_id=None):
        launched.append((task_id, source_id))
        await gate.wait()

    monkeypatch.setattr(indexing, "_run_indexing_subprocess", fake_run)
    yield type("S", (), {"redis": redis, "gate": gate, "launched": launched})
    gate.set()
    indexing._index_queue.clear()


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


@pytest.mark.asyncio
async def test_restore_from_redis_drops_duplicates_and_running_sources(started, monkeypatch):
    raw = [
        {"source_id": "atlas", "root_path": "/clone/atlas"},
        {"source_id": "borealis", "root_path": "/clone/borealis"},
        {"source_id": "borealis", "root_path": "/clone/borealis"},
        {"source_id": None, "root_path": "/dev/tree"},
        {"source_id": None, "root_path": "/dev/tree"},
    ]
    started.redis.data[f"{index_dedup._RUN_PREFIX}source:atlas"] = "task-from-worker-b"
    monkeypatch.setattr(progress_tracker, "_load_queue_from_redis", AsyncMock(return_value=raw))
    rewrite = AsyncMock()
    monkeypatch.setattr(progress_tracker, "_rewrite_queue_redis", rewrite)
    queue = indexing._index_queue
    count = await progress_tracker.recover_index_queue_into(asyncio.Lock(), queue)
    assert count == 2
    assert [index_dedup.entry_key(e) for e in queue] == ["source:borealis", "path:/dev/tree"]
    rewrite.assert_awaited_once()
    assert json.dumps(rewrite.await_args.args[0], sort_keys=True) == json.dumps(list(queue), sort_keys=True)
