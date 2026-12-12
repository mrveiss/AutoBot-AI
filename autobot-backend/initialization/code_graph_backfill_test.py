# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The startup backfill indexes only the sources that lack a code graph (#21010)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from initialization import code_graph_backfill as backfill


def _source(source_id, clone_path):
    return SimpleNamespace(id=source_id, clone_path=str(clone_path) if clone_path else None)


@pytest.fixture(autouse=True)
def _no_redis(monkeypatch):
    """The shared claim falls back to this process when Redis is unreachable; no test needs a live one."""
    monkeypatch.setattr("api.codebase_analytics.index_dedup.get_async_redis_client", AsyncMock(return_value=None))
    monkeypatch.setattr("api.codebase_analytics.index_dedup._running", {})


@pytest.fixture
def registry(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    sources = [_source("graphed", tmp_path / "a"), _source("missing", tmp_path / "b"), _source("nodir", tmp_path / "x")]
    with (
        patch("api.codebase_analytics.source_storage.list_sources", AsyncMock(return_value=sources)),
        patch("api.codebase_analytics.code_graph_queries.graphed_source_ids", AsyncMock(return_value={"graphed"})),
    ):
        yield sources


@pytest.mark.asyncio
async def test_only_a_source_with_a_checkout_and_no_graph_is_selected(registry):
    assert [s.id for s in await backfill.sources_missing_a_graph()] == ["missing"]


@pytest.mark.asyncio
async def test_backfill_indexes_only_the_missing_source(registry, tmp_path):
    run = AsyncMock(return_value=True)
    with (
        patch("api.knowledge_code_indexing.create_index_task", AsyncMock(return_value="t1")),
        patch("api.knowledge_code_indexing.run_code_index", run),
    ):
        assert await backfill.backfill_code_graphs() == 1
    run.assert_awaited_once_with("t1", "missing", str(tmp_path / "b"), False)


@pytest.mark.asyncio
async def test_one_failing_source_does_not_stop_the_next(registry):
    with (
        patch("api.knowledge_code_indexing.create_index_task", AsyncMock(side_effect=RuntimeError("x"))),
        patch("api.knowledge_code_indexing.run_code_index", AsyncMock()),
    ):
        assert await backfill.backfill_code_graphs() == 0


@pytest.mark.asyncio
async def test_a_failed_run_is_counted_and_the_loop_continues(tmp_path):
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
    sources = [_source("bad", tmp_path / "a"), _source("good", tmp_path / "b")]
    run = AsyncMock(side_effect=[False, True])
    with (
        patch("api.codebase_analytics.source_storage.list_sources", AsyncMock(return_value=sources)),
        patch("api.codebase_analytics.code_graph_queries.graphed_source_ids", AsyncMock(return_value=set())),
        patch("api.knowledge_code_indexing.create_index_task", AsyncMock(return_value="t1")),
        patch("api.knowledge_code_indexing.run_code_index", run),
        patch.object(backfill.logger, "info") as info,
    ):
        assert await backfill.backfill_code_graphs() == 1
    assert run.await_count == 2
    assert info.call_args.args[1:] == (1, 1)


@pytest.mark.asyncio
async def test_start_keeps_the_task_on_app_state(registry):
    app = SimpleNamespace(state=SimpleNamespace())
    with patch.object(backfill, "backfill_code_graphs", AsyncMock(return_value=0)) as run:
        backfill.start_code_graph_backfill(app)
        await app.state.code_graph_backfill_task
    run.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_source_claimed_by_another_worker_is_skipped(registry):
    from api.codebase_analytics import index_dedup

    assert await index_dedup.claim_run("source:missing", "other-worker") is None
    run = AsyncMock(return_value=True)
    with (
        patch("api.knowledge_code_indexing.create_index_task", AsyncMock(return_value="t1")),
        patch("api.knowledge_code_indexing.run_code_index", run),
    ):
        assert await backfill.backfill_code_graphs() == 0
    run.assert_not_awaited()


@pytest.mark.asyncio
async def test_stop_cancels_a_running_backfill_and_waits_for_it():
    import asyncio

    app = SimpleNamespace(state=SimpleNamespace(code_graph_backfill_task=asyncio.ensure_future(asyncio.sleep(60))))
    await backfill.stop_code_graph_backfill(app)
    assert app.state.code_graph_backfill_task.cancelled()


@pytest.mark.asyncio
async def test_a_source_whose_last_build_recorded_failures_is_not_complete():
    from api.codebase_analytics import code_graph_queries as cgq

    collection = AsyncMock()
    found = {
        "metadatas": [
            {"source_id": "ok", "last_run_failures": 0},
            {"source_id": "empty-ok"},
            {"source_id": "failed", "last_run_failures": 2},
        ]
    }
    with (
        patch.object(cgq, "get_existing_code_graph_collection", return_value=collection),
        patch.object(cgq.asyncio, "to_thread", AsyncMock(side_effect=[collection, found, collection, found])),
    ):
        assert await cgq.graphed_source_ids(complete_only=True) == {"ok", "empty-ok"}
        assert await cgq.graphed_source_ids() == {"ok", "empty-ok", "failed"}
