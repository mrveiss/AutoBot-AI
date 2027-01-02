# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A run that could not store some of its rows is not completed, and does not become what is read (#24432).

The real writers run against a collection with one failing write.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from api.codebase_analytics import chromadb_storage, index_fence, problem_storage, run_status, scanner, storage
from api.codebase_analytics.write_tally import RowsNotStored, require_every_row_stored, start_write_tally
from knowledge import code_generations
from tests.fixtures.paged_collection import PagedCollection

SID = "0a1b2c3d-0000-4000-8000-00000000000c"
PREVIOUS = code_generations.generation_name(SID, "00000001")


class _FlakyCollection(PagedCollection):
    """Upserts into ``stored``; the write numbers in ``failing`` raise."""

    def __init__(self, failing: tuple = (), error: str = "disk full"):
        super().__init__(is_async=True)
        self.stored: dict = {}
        self.writes, self.failing, self.error = 0, failing, error

    async def upsert(self, ids, documents=None, metadatas=None, embeddings=None):
        self.writes += 1
        if self.writes in self.failing:
            raise RuntimeError(self.error)
        self.stored.update(zip(ids, metadatas))

    async def count(self) -> int:
        return len(self.stored)


def _found_problems(count: int) -> list:
    return [{"type": "smell", "file_path": f"f{n}.py", "line": n} for n in range(count)]


async def _store_problems(collection) -> int:
    return await problem_storage._store_problems_batch_to_chromadb(collection, _found_problems(5), 0, source_id=SID)


async def test_one_failed_problem_chunk_is_reported_with_both_numbers(monkeypatch):
    monkeypatch.setattr(problem_storage, "CHROMADB_BATCH_SIZE", 2)
    start_write_tally()

    assert await _store_problems(_FlakyCollection(failing=(2,))) == 3

    with pytest.raises(RowsNotStored, match="2 of 5 items could not be stored: 5 found, 3 stored"):
        require_every_row_stored()


async def test_a_chunk_stored_by_the_stale_retry_is_not_counted_as_lost(monkeypatch):
    collection = _FlakyCollection(failing=(1,), error="collection does not exist")
    monkeypatch.setattr(problem_storage, "get_code_collection_async", AsyncMock(return_value=collection))
    start_write_tally()

    assert await _store_problems(collection) == 5
    require_every_row_stored()


@pytest.mark.parametrize("parallel", [False, True])
async def test_one_failed_batch_of_functions_and_classes_is_counted(monkeypatch, parallel):
    monkeypatch.setattr(chromadb_storage, "_record_batch_progress", AsyncMock())
    collection = _FlakyCollection(failing=(2,))
    rows = (["a", "b", "c"], ["da", "db", "dc"], [{"source_id": SID}] * 3)
    context = (3, 3, "task", AsyncMock(), MagicMock(), None, asyncio.Lock(), {})
    start_write_tally()

    if parallel:
        stored = await chromadb_storage._process_batches_parallel(collection, *rows, [0, 1, 2], 1, 2, *context)
    else:
        stored = await chromadb_storage._process_batches_sequential(collection, *rows, 1, *context)

    assert stored == 2 and sorted(collection.stored) == ["a", "c"]
    with pytest.raises(RowsNotStored, match="3 found, 2 stored"):
        require_every_row_stored()


class _PointerStore:
    """The runs collection with a live pointer to ``PREVIOUS``, and the collection the run creates."""

    def __init__(self):
        self.runs = _FlakyCollection()
        self.runs.rows = [(code_generations.pointer_id(SID), {"live": PREVIOUS}, "")]
        self.new = _FlakyCollection(failing=(2,))

    async def get_or_create_collection(self, name, metadata=None):
        return self.runs if name == code_generations.RUNS_COLLECTION else self.new

    async def get_collection_or_none(self, name):
        return None


@pytest.mark.parametrize("incremental", [False, True])
async def test_a_run_with_a_failed_write_is_recorded_failed_and_switches_nothing(monkeypatch, incremental):
    store = _PointerStore()
    records: dict = {}

    async def record(ids, documents=None, metadatas=None, embeddings=None):
        records.update(zip(ids, metadatas))
        store.runs.rows = [r for r in store.runs.rows if r[0] not in ids] + [(ids[0], metadatas[0], "")]

    monkeypatch.setattr(store.runs, "upsert", record)
    monkeypatch.setattr("knowledge.backends.get_async_default_client", AsyncMock(return_value=store))
    monkeypatch.setattr(storage, "get_async_default_client", AsyncMock(return_value=store))
    monkeypatch.setattr(run_status, "get_run_collection_async", storage.get_run_collection_async)
    monkeypatch.setattr(run_status, "_source_exists", AsyncMock(return_value=True))
    monkeypatch.setattr(index_fence, "run_ownership", AsyncMock(return_value=True))
    owned = MagicMock(eval=AsyncMock(return_value=1), zrem=AsyncMock())  # every in-flight mark is accepted
    monkeypatch.setattr(index_fence, "claim_redis", AsyncMock(return_value=owned))
    monkeypatch.setattr(problem_storage, "CHROMADB_BATCH_SIZE", 2)
    for name in ("_register_task", "_save_task_to_redis_bound", "_verify_chromadb_storage", "_run_cross_file_rules"):
        monkeypatch.setattr(scanner, name, AsyncMock())
    completed = MagicMock()
    monkeypatch.setattr(scanner, "_mark_task_completed_bound", completed)
    monkeypatch.setattr(scanner, "_mark_task_failed_bound", MagicMock())
    monkeypatch.setattr(scanner, "_update_task_phase_bound", MagicMock())

    async def phases(task_id, *_args, **_kwargs):
        if not incremental:
            await chromadb_storage._recreate_chromadb_collection(task_id, SID)
        await _store_problems(store.new)
        return {}, 0

    monkeypatch.setattr(scanner, "_ip_run_indexing_phases", phases)

    await scanner.do_indexing_with_progress("task", "/folder", SID)

    recorded = records[run_status.run_record_id(SID)]
    assert recorded["latest_status"] == run_status.STATUS_FAILED
    assert recorded["latest_reason"] == "2 of 5 items could not be stored: 5 found, 3 stored"
    completed.assert_not_called()
    pointer = await store.runs.get(ids=[code_generations.pointer_id(SID)], include=["metadatas"])
    assert code_generations.pointer_of(pointer)["live"] == PREVIOUS
