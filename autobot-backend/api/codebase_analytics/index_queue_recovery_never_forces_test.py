# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Recovering the index queue after a restart never forces a rebuild, and never starts a code-graph run (#23514).

A restart-recovered entry is analytics work (``_launch_job``); the code-graph run (``run_code_index``) is started
only by the route, the post-sync trigger and the startup backfill, and only the backfill is unforced by policy.
"""

import asyncio
import inspect
from collections import deque
from unittest.mock import AsyncMock

import fakeredis
import pytest
import pytest_asyncio

from api import knowledge_code_indexing
from api.codebase_analytics import index_dedup
from api.codebase_analytics import index_queue_reservation as res
from api.codebase_analytics import progress_tracker
from api.codebase_analytics.endpoints import indexing
from autobot_shared.eventually import eventually

ATLAS = {"source_id": "atlas", "root_path": "/clone/atlas"}


@pytest_asyncio.fixture
async def redis(monkeypatch):
    """A fake Redis behind every accessor the recovery and the drain read, holding one queued entry."""
    fake = fakeredis.FakeAsyncRedis(server=fakeredis.FakeServer(), decode_responses=True)
    monkeypatch.setattr(progress_tracker, "get_async_redis_client", AsyncMock(return_value=fake))
    monkeypatch.setattr(res, "get_async_redis_client", AsyncMock(return_value=fake))
    monkeypatch.setattr(index_dedup, "_redis", AsyncMock(return_value=fake))
    monkeypatch.setattr(res, "live_task_for", AsyncMock(return_value=None))
    monkeypatch.setattr(progress_tracker, "running_task_for", AsyncMock(return_value=None))
    monkeypatch.setattr(indexing, "_index_queue", deque())
    monkeypatch.setattr(indexing, "claim_run", AsyncMock(return_value=None))
    monkeypatch.setattr(indexing, "_purge_queued_duplicates", AsyncMock())
    monkeypatch.setattr(indexing, "_active_tasks", {})
    monkeypatch.setattr(indexing, "_current_indexing_task_id", None)
    await fake.rpush(res.QUEUE_REDIS_KEY, res.entry_raw(ATLAS))
    yield fake
    await fake.aclose()


@pytest.mark.asyncio
async def test_a_recovered_entry_carries_no_force_key(redis):
    assert await progress_tracker.recover_index_queue_into(asyncio.Lock(), indexing._index_queue) == 1

    assert [e["source_id"] for e in indexing._index_queue] == ["atlas"]
    assert all("force" not in entry for entry in indexing._index_queue)


@pytest.mark.asyncio
async def test_draining_a_recovered_entry_starts_analytics_not_a_code_graph_run(redis, monkeypatch):
    launch = AsyncMock()
    graph_run = AsyncMock()
    graph_queue = AsyncMock()
    monkeypatch.setattr(indexing, "_launch_job", launch)
    monkeypatch.setattr(knowledge_code_indexing, "run_code_index", graph_run)
    monkeypatch.setattr(knowledge_code_indexing, "queue_code_index", graph_queue)
    await progress_tracker.recover_index_queue_into(asyncio.Lock(), indexing._index_queue)

    await indexing._start_next_queued_job()
    await eventually(lambda: launch.await_count == 1)

    graph_run.assert_not_called()
    graph_queue.assert_not_called()


def test_the_queue_and_drain_code_never_names_the_code_graph_run_or_a_force_flag() -> None:
    for module in (progress_tracker, indexing):
        source = inspect.getsource(module)
        assert "run_code_index" not in source and "queue_code_index" not in source, module.__name__
    drain = "".join(inspect.getsource(getattr(indexing, n)) for n in ("_start_queued_entry", "_drain_once"))
    assert "force" not in drain
