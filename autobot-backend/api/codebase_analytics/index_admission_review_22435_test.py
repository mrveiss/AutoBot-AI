# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
# flake8: noqa: F811 -- the imported pytest fixture is re-declared as a test parameter
"""Review follow-ups to the one-job-per-source admission (#22435): queue checks, retries, lost claims."""

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from api.codebase_analytics import index_dedup, progress_tracker
from api.codebase_analytics.endpoints import indexing, queue
from api.codebase_analytics.index_one_job_per_source_22435_test import (  # noqa: F401 (fixture)
    SHORT_TTL_S,
    _fake_task,
    _queue_both,
    _seed_queue,
    _shared,
    started,
    wait_until,
)


@pytest.mark.asyncio
async def test_a_job_whose_claim_went_to_another_task_is_cancelled(started, monkeypatch):
    monkeypatch.setattr(index_dedup, "KEEPALIVE_INTERVAL_S", 0.01)
    await started.redis.set(f"{index_dedup._RUN_PREFIX}source:atlas", "t-other", nx=True, ex=SHORT_TTL_S)
    job = _fake_task()
    index_dedup.start_keepalive("source:atlas", "t1", job)
    await wait_until(job.cancelled)
    assert job.cancelled()


ATLAS = {"source_id": "atlas", "root_path": "/clone/atlas"}
BOREALIS = {"source_id": "borealis", "root_path": "/clone/borealis"}


@pytest.mark.asyncio
async def test_a_source_queued_by_another_worker_is_promoted_by_an_idle_worker(started):
    _seed_queue(started.redis, [ATLAS])  # worker A queued it and exited; this worker is idle with an empty deque
    answer = await indexing.start_or_queue_index("atlas", "/clone/atlas")
    assert (answer["status"], answer["position"]) == ("queued", 1)
    indexing._persist_queue_entry.assert_not_awaited()  # no duplicate enqueue
    await wait_until(lambda: len(started.launched) == 1)  # the scheduled promotion runs and starts it
    await asyncio.sleep(0.02)
    assert [s for _, s in started.launched] == ["atlas"] and _shared(started.redis) == []  # once, out of Redis


@pytest.mark.asyncio
async def test_the_current_job_route_reports_an_entry_only_the_shared_queue_holds(started):
    _seed_queue(started.redis, [ATLAS])
    body = json.loads((await indexing.get_current_indexing_job("atlas")).body)
    assert (body["status"], body["position"], body["task_id"]) == ("queued", 1, None)
    assert json.loads((await indexing.get_current_indexing_job("borealis")).body)["status"] == "idle"  # control


@pytest.mark.asyncio
async def test_the_queue_route_lists_the_shared_entries_after_this_workers(started, monkeypatch):
    monkeypatch.setattr(queue, "_active_tasks", {})
    indexing._index_queue.append(BOREALIS)
    _seed_queue(started.redis, [BOREALIS, ATLAS])
    body = json.loads((await queue.get_index_queue()).body)
    assert [e["source_id"] for e in body["queue"]] == ["borealis", "atlas"] and body["queue_length"] == 2


@pytest.mark.asyncio
async def test_an_idle_worker_starts_nothing_while_another_worker_holds_the_sources_mark(started, monkeypatch):
    monkeypatch.setattr(indexing, "INDEX_CONTENDED_RETRY_S", 0)
    mark = f"{index_dedup._QUEUED_PREFIX}source:borealis"
    started.redis.data[mark] = "worker-a-token"  # A won the mark and has not appended its entry yet
    answer = await indexing.start_or_queue_index("borealis", "/clone/borealis")
    assert answer["status"] == "contended" and not started.launched
    assert f"{index_dedup._RUN_PREFIX}source:borealis" not in started.redis.data  # no claim was taken either
    await progress_tracker._persist_queue_entry(BOREALIS)  # A appends, then releases its mark
    del started.redis.data[mark]
    assert (await indexing.start_or_queue_index("borealis", "/clone/borealis"))["status"] == "queued"
    await wait_until(lambda: len(started.launched) == 1)
    await asyncio.sleep(0.02)
    assert [s for _, s in started.launched] == ["borealis"]  # one accepted job for the concurrent requests


@pytest.mark.asyncio
async def test_an_entry_another_worker_already_consumed_is_not_launched_from_a_stale_local_copy(started):
    indexing._index_queue.append(dict(ATLAS))  # recovered into this worker; worker A started it, finished, took it out
    await indexing._start_next_queued_job()
    assert not started.launched and not indexing._index_queue
    indexing._index_queue.append({**ATLAS, "local_only": True})  # control: Redis never held this one
    await indexing._start_next_queued_job()
    assert [s for _, s in started.launched] == ["atlas"]


@pytest.mark.asyncio
async def test_an_entry_this_worker_wins_from_redis_is_launched_and_one_it_loses_is_not(started):
    await _queue_both(started.redis, [ATLAS])
    await indexing._start_next_queued_job()
    assert [s for _, s in started.launched] == ["atlas"] and not indexing._index_queue


@pytest.mark.asyncio
async def test_recovery_keeps_the_first_of_byte_identical_entries_in_redis_and_in_memory(started):
    _seed_queue(started.redis, [ATLAS, BOREALIS, ATLAS])
    await progress_tracker.recover_index_queue_into(asyncio.Lock(), indexing._index_queue)
    assert [e["source_id"] for e in indexing._index_queue] == ["atlas", "borealis"]
    assert _shared(started.redis) == ["source:atlas", "source:borealis"]  # not [borealis, atlas]: the first stays


@pytest.mark.asyncio
async def test_a_contended_claim_keeps_the_queued_entry(started, monkeypatch):
    monkeypatch.setattr(indexing, "claim_run", AsyncMock(return_value=index_dedup.CONTENDED))
    job = {"source_id": "atlas", "root_path": "/clone/atlas"}
    assert await indexing._start_queued_entry(job) is False
    assert indexing._index_queue[0] == job
    indexing._persist_queue_entry.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_drain_that_leaves_work_queued_and_nothing_running_schedules_a_retry(started, monkeypatch):
    async def fail_and_requeue(job):
        await indexing._store_entry(job)
        return False

    monkeypatch.setattr(indexing, "_start_queued_entry", fail_and_requeue)
    retry = MagicMock()
    monkeypatch.setattr(indexing, "fire_and_forget", retry)
    monkeypatch.setattr(indexing, "_retry_drain", MagicMock())
    await _queue_both(started.redis, [ATLAS])
    await indexing._start_next_queued_job()
    retry.assert_called_once()
    retry.reset_mock()
    await indexing._start_next_queued_job(attempt=indexing._DRAIN_RETRY_MAX)
    retry.assert_not_called()


@pytest.mark.asyncio
async def test_an_idle_worker_with_only_shared_work_left_retries_the_drain(started, monkeypatch):
    monkeypatch.setattr(indexing, "_drain_once", AsyncMock(return_value=False))
    retry = MagicMock()
    monkeypatch.setattr(indexing, "fire_and_forget", retry)
    monkeypatch.setattr(indexing, "_retry_drain", MagicMock())
    await indexing._start_next_queued_job()
    retry.assert_not_called()  # nothing anywhere: no retry
    _seed_queue(started.redis, [ATLAS])  # an empty deque must not hide an entry only Redis holds
    await indexing._start_next_queued_job()
    retry.assert_called_once()


@pytest.mark.asyncio
async def test_the_contended_retry_delay_is_finite_and_short(monkeypatch):
    monkeypatch.setenv("AUTOBOT_CODEBASE_INDEX_CONTENDED_RETRY_S", "inf")
    assert index_dedup._contended_retry_s() == index_dedup._CONTENDED_RETRY_MAX_S
    monkeypatch.setenv("AUTOBOT_CODEBASE_INDEX_CONTENDED_RETRY_S", "0")
    assert index_dedup._contended_retry_s() == 0.0
    monkeypatch.setenv("AUTOBOT_CODEBASE_INDEX_CONTENDED_RETRY_S", "nan")
    assert index_dedup._contended_retry_s() == index_dedup.INDEX_CONTENDED_RETRY_DEFAULT_S
