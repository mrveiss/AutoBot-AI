# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""One task driven running -> failed: the three status routes agree, and the finished record stays (#18764)."""

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import fakeredis
import pytest

from api.codebase_analytics import index_target, progress_tracker, run_status, scanner, subprocess_runner
from api.codebase_analytics.endpoints import indexing, stats

TASK, SOURCE, STARTED = "task-18764", "atlas", "2026-01-01T00:00:00+00:00"


@pytest.fixture
def world(monkeypatch):
    """The real task record over an in-memory Redis; no Chroma, no other worker, no queue."""
    redis, run = fakeredis.FakeAsyncRedis(server=fakeredis.FakeServer(), decode_responses=True), {}
    monkeypatch.setattr(progress_tracker, "get_async_redis_client", AsyncMock(return_value=redis))
    monkeypatch.setattr(run_status, "describe_run_state", AsyncMock(side_effect=lambda *a, **k: dict(run) or None))
    monkeypatch.setattr(index_target, "peek_running_task", AsyncMock(return_value=None))
    monkeypatch.setattr(indexing, "find_queued", AsyncMock(return_value=None))
    collection = MagicMock()
    collection.get.return_value = {"metadatas": []}
    monkeypatch.setattr(stats, "get_code_collection", lambda *_: collection)
    monkeypatch.setitem(scanner.indexing_tasks, TASK, {})
    return redis, run


async def _three_views() -> tuple[dict, dict, dict]:
    status = json.loads((await indexing.get_indexing_status(task_id=TASK)).body)
    current = json.loads((await indexing.get_current_indexing_job(source_id=SOURCE)).body)
    listed = json.loads((await stats.get_codebase_stats(source_id=SOURCE)).body)
    return status, current, listed


async def _the_worker_reports(progress: int) -> None:
    state = {"status": "running", "source_id": SOURCE, "started_at": STARTED, "progress": {"current": progress}}
    await progress_tracker._save_task_to_redis(TASK, {TASK: state})


@pytest.mark.asyncio
async def test_the_three_routes_agree_while_the_job_runs_and_after_it_fails(world, monkeypatch):
    redis, run = world
    job = asyncio.get_running_loop().create_future()
    monkeypatch.setattr(indexing, "_current_indexing_task_id", TASK)
    monkeypatch.setitem(scanner._active_tasks, TASK, job)
    scanner.indexing_tasks[TASK] = {"status": "running", "source_id": SOURCE, "progress": {"current": 0}}
    await _the_worker_reports(7100)

    status, current, listed = await _three_views()
    assert {status["status"], current["status"]} == {"running"} and listed["status"] == "indexing"
    assert status["progress"] == current["progress"] == listed["indexing"]["progress"] == {"current": 7100}

    monkeypatch.setattr(subprocess_runner, "_launch_and_wait", AsyncMock(return_value=(1, "")))
    monkeypatch.setattr(subprocess_runner, "record_run_finished", AsyncMock())
    adopt = subprocess_runner.partial(progress_tracker.adopt_saved_task, indexing_tasks=scanner.indexing_tasks)
    await subprocess_runner._supervise_subprocess(
        TASK, "/src", scanner._mark_task_failed_bound, scanner._save_task_to_redis_bound, SOURCE, adopt
    )
    run.update(run_id=TASK, status="failed", partial=True, reason="crashed")
    monkeypatch.setattr(indexing, "_current_indexing_task_id", None)  # the done callback freed the slot

    status, current, listed = await _three_views()
    error = status["error"]
    assert status["status"] == "failed" and error
    for view in (current, listed):
        assert view["last_job"] == {"task_id": TASK, "status": "failed", "error": error}
    assert listed["status"] != "indexing" and "indexing" not in listed
    assert status["progress"] == {"current": 7100} and status["started_at"] == STARTED


@pytest.mark.asyncio
async def test_a_finished_record_cannot_be_rewritten(world):
    redis, _run = world
    key = f"{progress_tracker._TASK_REDIS_PREFIX}{TASK}"
    await progress_tracker._save_task_to_redis(TASK, {TASK: {"status": "failed", "started_at": STARTED}})
    saved = await redis.get(key)

    await _the_worker_reports(0)

    assert saved and await redis.get(key) == saved


@pytest.mark.asyncio
async def test_an_abandoned_run_is_ended_on_all_three_routes(world, monkeypatch):
    _redis, run = world
    await _the_worker_reports(7100)
    monkeypatch.setattr(indexing, "_current_indexing_task_id", TASK)
    monkeypatch.setitem(scanner._active_tasks, TASK, asyncio.get_running_loop().create_future())
    scanner.indexing_tasks[TASK] = {"status": "running", "source_id": SOURCE}
    run.update(run_id=TASK, status=run_status.STATUS_ABANDONED, partial=True, reason="")

    status, current, listed = await _three_views()

    assert status["status"] == current["status"] == run_status.STATUS_ABANDONED and status["error"]
    assert not current["has_active_job"] and listed["status"] != "indexing"
    assert (
        current["last_job"] == listed["last_job"] == {"task_id": TASK, "status": "abandoned", "error": status["error"]}
    )
