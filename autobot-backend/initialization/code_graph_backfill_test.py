# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The startup backfill indexes only the sources that lack a code graph (#21010)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from api.codebase_analytics import code_graph_queries as cgq
from api.codebase_analytics import index_dedup
from initialization import code_graph_backfill as backfill
from testkit.fake_graph_collection import FakeGraphCollection, provenance


def _source(source_id, clone_path):
    return SimpleNamespace(id=source_id, clone_path=str(clone_path) if clone_path else None)


@pytest.fixture(autouse=True)
def _no_redis(monkeypatch):
    """Redis disabled by config: the only case where the claim is process-local (enabled but unreachable is
    CONTENDED, #22435, and would skip every source); no test needs a live one."""
    monkeypatch.setattr("api.codebase_analytics.index_dedup.config.redis.enabled", False)
    monkeypatch.setattr("api.codebase_analytics.index_dedup.get_async_redis_client", AsyncMock(return_value=None))
    monkeypatch.setattr("api.codebase_analytics.index_dedup._running", {})
    monkeypatch.setattr("api.codebase_analytics.index_dedup._local_only", {})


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
    create = AsyncMock()
    with (
        patch("api.knowledge_code_indexing.create_index_task", create),
        patch("api.knowledge_code_indexing.run_code_index", run),
    ):
        assert await backfill.backfill_code_graphs() == 1
    task_id, source_id, root, force = run.await_args.args
    assert (source_id, root, force) == ("missing", str(tmp_path / "b"), False)  # #23514: never a forced re-embed
    assert run.await_args.kwargs == {"trigger": "backfill"}
    create.assert_awaited_once_with(
        task_id
    )  # the claim's id is the status row's id, so an attaching caller can follow it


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
    assert await index_dedup.claim_run(index_dedup.graph_key("missing"), "other-worker") is None
    run = AsyncMock(return_value=True)
    with (
        patch("api.knowledge_code_indexing.create_index_task", AsyncMock(return_value="t1")),
        patch("api.knowledge_code_indexing.run_code_index", run),
    ):
        assert await backfill.backfill_code_graphs() == 0
    run.assert_not_awaited()


@pytest.mark.asyncio
async def test_stop_cancels_a_running_backfill_and_waits_for_it():
    app = SimpleNamespace(state=SimpleNamespace(code_graph_backfill_task=asyncio.ensure_future(asyncio.sleep(60))))
    await backfill.stop_code_graph_backfill(app)
    assert app.state.code_graph_backfill_task.cancelled()


@pytest.mark.asyncio
async def test_a_source_whose_last_build_recorded_failures_is_not_complete():
    records = [
        provenance(source_id="ok"),
        provenance(source_id="failed"),
    ]
    records[1][1]["last_run_failures"] = 2
    records[0][1]["last_run_failures"] = 0
    with patch.object(cgq, "get_existing_code_graph_collection", return_value=FakeGraphCollection(records)):
        assert await cgq.graphed_source_ids(complete_only=True) == {"ok"}
        assert await cgq.graphed_source_ids() == {"ok", "failed"}


@pytest.mark.asyncio
async def test_a_build_that_lost_its_claim_does_not_abort_the_backfill(tmp_path):
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
    sources = [_source("lost", tmp_path / "a"), _source("next", tmp_path / "b")]
    started = asyncio.Event()

    async def run(_task_id, source_id, _root, _force, *, trigger):
        assert trigger == "backfill"
        if source_id == "lost":
            started.set()
            await asyncio.Event().wait()  # until the keepalive cancels it
        return True

    async def lose_claim():
        await started.wait()
        for task in index_dedup._local_tasks.values():
            task.cancel()

    with (
        patch("api.codebase_analytics.source_storage.list_sources", AsyncMock(return_value=sources)),
        patch("api.codebase_analytics.code_graph_queries.graphed_source_ids", AsyncMock(return_value=set())),
        patch("api.knowledge_code_indexing.create_index_task", AsyncMock()),
        patch("api.knowledge_code_indexing.run_code_index", run),
    ):
        canceller = asyncio.ensure_future(lose_claim())
        assert await asyncio.wait_for(backfill.backfill_code_graphs(), 5) == 1  # "next" still built
        await canceller


@pytest.mark.asyncio
async def test_a_shutdown_cancellation_still_propagates_out_of_the_backfill(tmp_path):
    (tmp_path / "a").mkdir()
    started = asyncio.Event()

    async def run(*_args, trigger):
        assert trigger == "backfill"
        started.set()
        await asyncio.Event().wait()

    with (
        patch(
            "api.codebase_analytics.source_storage.list_sources",
            AsyncMock(return_value=[_source("slow", tmp_path / "a")]),
        ),
        patch("api.codebase_analytics.code_graph_queries.graphed_source_ids", AsyncMock(return_value=set())),
        patch("api.knowledge_code_indexing.create_index_task", AsyncMock()),
        patch("api.knowledge_code_indexing.run_code_index", run),
    ):
        task = asyncio.ensure_future(backfill.backfill_code_graphs())
        await asyncio.wait_for(started.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 5)


@pytest.mark.asyncio
async def test_a_failing_source_is_logged_at_error_with_its_traceback(tmp_path, caplog):
    """A broken call (here a signature mismatch) reads as an error with its cause, not a one-line warning."""
    for name in ("bad", "good"):
        (tmp_path / name).mkdir()
    sources = [_source("bad", tmp_path / "bad"), _source("good", tmp_path / "good")]
    run = AsyncMock(side_effect=[TypeError("unexpected keyword argument 'trigger'"), True])
    with (
        patch("api.codebase_analytics.source_storage.list_sources", AsyncMock(return_value=sources)),
        patch("api.codebase_analytics.code_graph_queries.graphed_source_ids", AsyncMock(return_value=set())),
        patch("api.knowledge_code_indexing.create_index_task", AsyncMock()),
        patch("api.knowledge_code_indexing.run_code_index", run),
        caplog.at_level("ERROR", logger=backfill.logger.name),
    ):
        assert await backfill.backfill_code_graphs() == 1  # "good" still built
    [record] = [r for r in caplog.records if "failed for source bad" in r.getMessage()]
    assert record.levelname == "ERROR" and record.exc_info and record.exc_info[0] is TypeError
