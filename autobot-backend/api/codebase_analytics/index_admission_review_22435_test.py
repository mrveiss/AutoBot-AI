# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
# flake8: noqa: F811 -- the imported pytest fixture is re-declared as a test parameter
"""Review follow-ups to the one-job-per-source admission (#22435): queue checks, retries, lost claims."""

import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from api.codebase_analytics import index_dedup, progress_tracker
from api.codebase_analytics.endpoints import indexing
from api.codebase_analytics.index_one_job_per_source_22435_test import (  # noqa: F401 (fixture)
    SHORT_TTL_S,
    _fake_task,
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


@pytest.mark.asyncio
async def test_a_source_queued_by_another_worker_is_not_started_on_an_idle_worker(started, monkeypatch):
    promote = MagicMock()
    monkeypatch.setattr(indexing, "fire_and_forget", promote)
    entry = {"source_id": "atlas", "root_path": "/clone/atlas"}
    started.redis.lists[progress_tracker._QUEUE_REDIS_KEY] = [json.dumps(entry)]
    answer = await indexing.start_or_queue_index("atlas", "/clone/atlas")
    assert (answer["status"], answer["position"]) == ("queued", 1)
    assert not started.launched
    promote.assert_called_once()
    promote.call_args.args[0].close()


@pytest.mark.asyncio
async def test_a_contended_claim_keeps_the_queued_entry(started, monkeypatch):
    monkeypatch.setattr(indexing, "claim_run", AsyncMock(return_value=index_dedup.CONTENDED))
    job = {"source_id": "atlas", "root_path": "/clone/atlas"}
    assert await indexing._start_queued_entry(job) is False
    assert indexing._index_queue[0] == job
    indexing._persist_queue_entry.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_drain_that_leaves_work_queued_and_nothing_running_schedules_a_retry(started, monkeypatch):
    monkeypatch.setattr(indexing, "_start_queued_entry", AsyncMock(return_value=False))
    retry = MagicMock()
    monkeypatch.setattr(indexing, "fire_and_forget", retry)
    monkeypatch.setattr(indexing, "_retry_drain", MagicMock())
    indexing._index_queue.append({"source_id": "atlas", "root_path": "/clone/atlas"})
    await indexing._start_next_queued_job()
    retry.assert_called_once()
    retry.reset_mock()
    await indexing._start_next_queued_job(attempt=indexing._DRAIN_RETRY_MAX)
    retry.assert_not_called()


@pytest.mark.asyncio
async def test_the_contended_retry_delay_is_finite_and_short(monkeypatch):
    monkeypatch.setenv("AUTOBOT_CODEBASE_INDEX_CONTENDED_RETRY_S", "inf")
    assert index_dedup._contended_retry_s() == index_dedup._CONTENDED_RETRY_MAX_S
    monkeypatch.setenv("AUTOBOT_CODEBASE_INDEX_CONTENDED_RETRY_S", "0")
    assert index_dedup._contended_retry_s() == 0.0
    monkeypatch.setenv("AUTOBOT_CODEBASE_INDEX_CONTENDED_RETRY_S", "nan")
    assert index_dedup._contended_retry_s() == index_dedup.INDEX_CONTENDED_RETRY_DEFAULT_S
