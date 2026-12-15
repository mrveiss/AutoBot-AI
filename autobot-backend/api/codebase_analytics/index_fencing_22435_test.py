# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Lease fencing: a run that lost its source claim writes nothing more (#22435)."""

import asyncio
import contextvars
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from api.codebase_analytics import chromadb_storage, file_analyzer, index_dedup, problem_storage, scanner
from api.codebase_analytics.endpoints import indexing
from api.codebase_analytics.index_fence import IndexLeaseLost, bind_run, ensure_lease
from constants.path_constants import PATH

KEY = "source:src-1"


class FakeRedis:
    def __init__(self, holder):
        self.holder = holder

    async def get(self, name):
        return self.holder


def _holder(monkeypatch, holder):
    monkeypatch.setattr(index_dedup, "_redis", AsyncMock(return_value=FakeRedis(holder)))


@pytest.fixture
def fenced(monkeypatch):
    """A run ("mine") bound to src-1 that holds its claim; flip it with ``_holder(monkeypatch, "newer")``."""
    _holder(monkeypatch, "mine")
    ctx = contextvars.copy_context()
    ctx.run(bind_run, "src-1", None, "mine")
    return ctx


async def _in(ctx, coro_fn, *args, **kwargs):
    """Run an async call inside the run's context, where the fence is bound."""
    return await asyncio.get_running_loop().create_task(coro_fn(*args, **kwargs), context=ctx)


async def test_holds_run_true_for_owner_bytes_and_unowned(monkeypatch):
    _holder(monkeypatch, b"mine")
    assert await index_dedup.holds_run(KEY, "mine") is True
    _holder(monkeypatch, None)
    assert await index_dedup.holds_run(KEY, "mine") is True


async def test_holds_run_false_when_another_task_holds_it(monkeypatch):
    _holder(monkeypatch, "newer")
    assert await index_dedup.holds_run(KEY, "mine") is False


async def test_holds_run_true_when_redis_is_unavailable(monkeypatch):
    monkeypatch.setattr(index_dedup, "_redis", AsyncMock(return_value=None))
    assert await index_dedup.holds_run(KEY, "mine") is True


async def test_ensure_lease_is_a_noop_without_a_bound_run():
    await ensure_lease()


async def test_a_run_holding_its_claim_writes_normally(fenced):
    collection = MagicMock(upsert=AsyncMock())
    await _in(fenced, chromadb_storage._upsert_with_stale_retry, collection, ["a"], ["d"], [{}], None, "mine", 1)
    collection.upsert.assert_awaited_once()


async def test_a_run_that_lost_its_claim_performs_no_further_write(fenced, monkeypatch):
    collection = MagicMock(upsert=AsyncMock())
    await _in(fenced, chromadb_storage._upsert_with_stale_retry, collection, ["a"], ["d"], [{}], None, "mine", 1)
    _holder(monkeypatch, "newer")
    with pytest.raises(IndexLeaseLost):
        await _in(fenced, chromadb_storage._upsert_with_stale_retry, collection, ["b"], ["d"], [{}], None, "mine", 2)
    assert collection.upsert.await_count == 1


async def test_the_stale_retry_upsert_is_fenced(fenced, monkeypatch):
    fresh = MagicMock(upsert=AsyncMock())

    async def go_stale(**_):
        _holder(monkeypatch, "newer")  # the takeover lands between the first write and its retry
        raise RuntimeError("collection does not exist")

    stale = MagicMock(upsert=AsyncMock(side_effect=go_stale))
    monkeypatch.setattr(chromadb_storage, "get_code_collection_async", AsyncMock(return_value=fresh))
    with pytest.raises(IndexLeaseLost):
        await _in(fenced, chromadb_storage._upsert_with_stale_retry, stale, ["a"], ["d"], [{}], None, "mine", 1)
    fresh.upsert.assert_not_awaited()


async def test_a_lost_claim_in_the_parallel_gather_ends_the_run(fenced, monkeypatch):
    _holder(monkeypatch, "newer")
    collection = MagicMock(upsert=AsyncMock())
    monkeypatch.setattr(chromadb_storage, "_record_batch_progress", AsyncMock(return_value=1))
    with pytest.raises(IndexLeaseLost):
        await _in(
            fenced, chromadb_storage._process_batches_parallel,
            collection, ["a", "b"], ["d", "d"], [{}, {}], [0, 1], 1, 2, 2, 2, "mine", None, None, None, None, {},
        )  # fmt: skip
    collection.upsert.assert_not_awaited()


async def test_source_document_deletion_stops_when_the_claim_is_lost(fenced, monkeypatch):
    collection = MagicMock(get=AsyncMock(return_value={"ids": ["a", "b"]}), delete=AsyncMock())
    _holder(monkeypatch, "newer")
    with pytest.raises(IndexLeaseLost):
        await _in(fenced, chromadb_storage._delete_source_documents, collection, "mine", "src-1")
    collection.delete.assert_not_awaited()


async def test_a_lost_claim_during_collection_recreate_is_raised_not_a_failed_init(fenced, monkeypatch):
    """A lost claim inside _recreate_chromadb_collection ends the run superseded, never as None to retry."""
    collection = MagicMock(get=AsyncMock(return_value={"ids": ["a"]}), delete=AsyncMock())
    client = MagicMock(get_or_create_collection=AsyncMock(return_value=collection))
    monkeypatch.setattr("knowledge.backends.get_async_default_client", AsyncMock(return_value=client))
    _holder(monkeypatch, "newer")
    with pytest.raises(IndexLeaseLost):
        await _in(fenced, chromadb_storage._recreate_chromadb_collection, "mine", source_id="src-1")
    collection.delete.assert_not_awaited()


async def test_hardcodes_are_not_stored_after_losing_the_claim(fenced, monkeypatch):
    _holder(monkeypatch, "newer")
    connect = AsyncMock()
    monkeypatch.setattr(chromadb_storage, "get_redis_connection", connect)
    with pytest.raises(IndexLeaseLost):
        await _in(fenced, chromadb_storage._store_hardcodes_to_redis, [{"type": "ip"}], "mine", source_id="src-1")
    connect.assert_not_awaited()


async def test_problem_chunk_write_and_its_retry_are_fenced(fenced, monkeypatch):
    collection = MagicMock(upsert=AsyncMock())
    assert await _in(fenced, problem_storage._upsert_problem_chunk, collection, ["a"], ["d"], [{}]) is True
    _holder(monkeypatch, "newer")
    with pytest.raises(IndexLeaseLost):
        await _in(fenced, problem_storage._upsert_problem_chunk, collection, ["b"], ["d"], [{}])
    assert collection.upsert.await_count == 1


async def test_file_batch_results_re_raise_a_lost_claim():
    with pytest.raises(IndexLeaseLost):
        await file_analyzer._process_batch_results([IndexLeaseLost(KEY)], [Path("a.py")], Path("."), [])


async def test_scan_codebase_does_not_turn_a_lost_claim_into_a_500(monkeypatch):
    monkeypatch.setattr(scanner, "_scan_and_process", AsyncMock(side_effect=IndexLeaseLost(KEY)))
    with pytest.raises(IndexLeaseLost):
        await scanner.scan_codebase(root_path=".", redis_client=MagicMock())
    monkeypatch.setattr(scanner, "_scan_and_process", AsyncMock(side_effect=ValueError("x")))
    with pytest.raises(HTTPException):
        await scanner.scan_codebase(root_path=".", redis_client=MagicMock())


async def test_a_rootless_queued_entry_is_claimed_under_the_key_the_workers_fence_reads(monkeypatch):
    claimed = []

    async def claim(key, task_id):
        claimed.append(key)

    monkeypatch.setattr(indexing, "claim_run", claim)
    monkeypatch.setattr(indexing, "_purge_queued_duplicates", AsyncMock())
    monkeypatch.setattr(indexing, "_launch_job", AsyncMock())
    assert await indexing._start_queued_entry({"source_id": None, "root_path": None}) is True
    worker_key = bind_run(None, str(PATH.PROJECT_ROOT), "t").key
    assert claimed == [worker_key] == [index_dedup.entry_key({"root_path": None})] == [f"path:{PATH.PROJECT_ROOT}"]


async def test_a_superseded_run_ends_cancelled_not_failed_and_leaves_the_run_record(monkeypatch):
    save, finished = AsyncMock(), AsyncMock()
    monkeypatch.setattr(scanner, "_save_task_to_redis_bound", save)
    monkeypatch.setattr(scanner, "record_run_finished", finished)
    scanner.indexing_tasks["mine"] = {"status": "running"}
    try:
        await scanner._end_superseded("mine", KEY)
        assert scanner.indexing_tasks["mine"]["status"] == "cancelled"
    finally:
        scanner.indexing_tasks.pop("mine", None)
    save.assert_awaited_once_with("mine")
    finished.assert_not_awaited()
