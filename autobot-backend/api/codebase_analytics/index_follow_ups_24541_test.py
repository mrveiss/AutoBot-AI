# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24541: index generations when a source is deleted, a run record is lost or a collection is gone."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from chromadb.errors import NotFoundError

from api.codebase_analytics import (
    chromadb_storage,
    collection_retirement,
    run_status,
    scanner,
    source_service,
    storage,
    subprocess_runner,
)
from api.codebase_analytics.code_generations_24434_test import client  # noqa: F401 - the fixture
from api.codebase_analytics.code_generations_24434_test import (
    LEGACY,
    SID_A,
    _write_run,
)
from knowledge import code_generations, graph_buckets
from utils.async_chromadb_client import AsyncChromaClient


@pytest.fixture
def records(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(run_status, "get_run_collection_async", storage.get_run_collection_async)
    monkeypatch.setattr(run_status, "_source_exists", AsyncMock(return_value=True))
    return client


async def test_a_source_deleted_while_it_is_indexed_leaves_no_collection_and_no_pointer(records, monkeypatch):
    """The delete's purge ran before the run's last writes, which then stayed for good."""
    for name in ("_register_task", "_save_task_to_redis_bound"):
        monkeypatch.setattr(scanner, name, AsyncMock())

    async def phases(task_id, *_args, **_kwargs):
        await collection_retirement.purge_source_generations(SID_A)  # the person deletes the source
        monkeypatch.setattr(run_status, "_source_exists", AsyncMock(return_value=False))
        await chromadb_storage._recreate_chromadb_collection(task_id, SID_A)
        return {}, 0

    async def finish(*_args):
        await collection_retirement.switch_to_run_generation(SID_A)

    monkeypatch.setattr(scanner, "_ip_run_indexing_phases", phases)
    monkeypatch.setattr(scanner, "_finish_run", finish)

    await scanner.do_indexing_with_progress("task", "/folder", SID_A)

    assert records.generations(SID_A) == []
    runs = records.collections[code_generations.RUNS_COLLECTION]
    assert (await runs.get(ids=[code_generations.pointer_id(SID_A)], include=["metadatas"]))["ids"] == []


async def test_the_delete_purges_the_index_again_once_the_record_is_gone(monkeypatch):
    purge = AsyncMock()
    monkeypatch.setattr(source_service, "_purge_source_index", purge)
    monkeypatch.setattr(source_service, "_purge_source_graph", AsyncMock())
    monkeypatch.setattr(source_service, "_propose_run_record_removal", AsyncMock())

    await source_service._clean_up_after_delete(SID_A, "atlas")

    purge.assert_awaited_once_with(SID_A)


async def test_a_cancelled_run_still_removes_what_it_wrote_for_a_deleted_source(monkeypatch):
    """The supervisor raised the cancellation on before the purge; a second cancel must not cut the purge short."""
    waiting, purging, release, purged = (asyncio.Event() for _ in range(4))

    async def never_exits(*_args):
        waiting.set()
        await asyncio.Event().wait()

    async def purge(_source_id):
        purging.set()
        await release.wait()
        purged.set()

    for name in ("record_run_started", "record_run_finished", "_spawn_worker", "_kill_worker"):
        monkeypatch.setattr(subprocess_runner, name, AsyncMock())
    monkeypatch.setattr(subprocess_runner, "_wait_with_watchdog", never_exits)
    monkeypatch.setattr(run_status, "_source_exists", AsyncMock(return_value=False))
    monkeypatch.setattr(source_service, "_purge_source_index", purge)
    run = asyncio.create_task(subprocess_runner._supervise_subprocess("task", "/folder", None, None, SID_A))

    await asyncio.wait_for(waiting.wait(), timeout=1)
    run.cancel()
    await asyncio.wait_for(purging.wait(), timeout=1)
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run
    release.set()
    await asyncio.wait_for(purged.wait(), timeout=1)


async def test_run_records_are_copied_under_the_lock_that_their_removal_holds(records, monkeypatch):
    """An approved removal between the read and the add brought the record back."""
    legacy = await records.get_or_create_collection(LEGACY)
    await legacy.upsert(["codebase_run_x"], ["record"], [{"type": "run_status"}])
    runs = await records.get_or_create_collection(code_generations.RUNS_COLLECTION)
    held = []
    for collection, method in ((legacy, "get"), (runs, "add")):
        real = getattr(collection, method)

        async def spy(*args, _real=real, **kwargs):
            held.append(run_status.RECORD_LOCK.locked())
            return await _real(*args, **kwargs)

        monkeypatch.setattr(collection, method, spy)

    await collection_retirement._copy_run_records(records, legacy)

    assert held and all(held)


async def _full_run(run_id: str, *, switch: bool) -> None:
    await run_status.record_run_started(SID_A, run_id)
    await _write_run(SID_A, "f1", complete=switch, run_id=run_id)


async def test_a_run_that_stopped_after_its_switch_says_the_findings_are_its_own(records):
    """It claimed the findings of the last completed run while showing its own."""
    await _full_run("one", switch=True)
    await run_status.record_run_finished(SID_A, "one", run_status.STATUS_COMPLETED)
    await _full_run("two", switch=True)
    await run_status.record_run_finished(SID_A, "two", run_status.STATUS_FAILED, "boom")

    state = await run_status.describe_run_state(SID_A)

    assert "this run's own" in state["reason"] and "shows_last_complete" not in state

    await _full_run("three", switch=False)  # the shown index is still the unrecorded one
    await run_status.record_run_finished(SID_A, "three", run_status.STATUS_FAILED, "boom")

    state = await run_status.describe_run_state(SID_A)
    assert state["reason"] == "boom" and "shows_last_complete" not in state


async def test_after_an_unfinished_incremental_run_nothing_is_claimed(records, monkeypatch):
    """The incremental run wrote into the shown index, which was then called the last complete result."""
    await _full_run("one", switch=True)
    await run_status.record_run_finished(SID_A, "one", run_status.STATUS_COMPLETED)
    monkeypatch.setattr(run_status, "truthy", lambda _value: True)
    await run_status.record_run_started(SID_A, "half")
    await run_status.record_run_finished(SID_A, "half", run_status.STATUS_KILLED, "killed")
    monkeypatch.setattr(run_status, "truthy", lambda _value: False)
    await _full_run("two", switch=False)
    await run_status.record_run_finished(SID_A, "two", run_status.STATUS_FAILED, "boom")

    state = await run_status.describe_run_state(SID_A)

    assert state["reason"] == "boom" and "shows_last_complete" not in state


async def test_a_run_whose_completion_cannot_be_recorded_fails_and_keeps_the_older_indexes(records, monkeypatch):
    """It reported success and removed older indexes while the record still said otherwise."""
    await _write_run(SID_A, "f1")
    for name in ("_save_task_to_redis_bound", "_verify_chromadb_storage", "_run_cross_file_rules"):
        monkeypatch.setattr(scanner, name, AsyncMock())
    completed, retire = MagicMock(), AsyncMock()
    monkeypatch.setattr(scanner, "_mark_task_completed_bound", completed)
    monkeypatch.setattr(scanner, "retire_superseded", retire)
    monkeypatch.setattr(run_status, "get_run_collection_async", AsyncMock(return_value=None))

    with pytest.raises(RuntimeError, match="unavailable"):
        await scanner._finish_run("task", "/folder", SID_A, {}, 0, MagicMock(), AsyncMock())

    completed.assert_not_called()
    retire.assert_not_awaited()


async def test_a_record_lookup_through_a_removed_old_collection_finds_no_record():
    """A client still holding the removed collection turned "no earlier run" into an error."""
    empty = {"ids": [], "metadatas": []}
    runs = MagicMock(get=AsyncMock(return_value=empty))
    gone = MagicMock(get=AsyncMock(side_effect=NotFoundError("gone")))
    store = MagicMock(get_collection_or_none=AsyncMock(return_value=gone))

    got = await code_generations.RunRecords(runs, store).get(ids=["codebase_run_x"], include=["metadatas"])

    assert got == empty


async def test_a_collection_removed_elsewhere_is_not_served_from_the_cache():
    """The cached handle of the removed old collection failed a source's delete."""
    raw = MagicMock()
    chroma = AsyncChromaClient(raw)
    held = await chroma.get_collection_or_none(LEGACY)
    assert held is not None
    assert await chroma.get_collection_or_none(LEGACY) is held  # the same collection keeps its handle

    raw.get_collection.side_effect = NotFoundError("removed by another client")

    assert await chroma.get_collection_or_none(LEGACY) is None


async def test_unreadable_pointers_leave_only_the_code_section_incomplete(records, monkeypatch):
    docs = await records.get_or_create_collection("autobot_docs")
    await docs.upsert(["d1"], ["doc"], [{"type": "doc"}])
    await _write_run(SID_A, "f1")
    monkeypatch.setattr(graph_buckets, "live_generations", AsyncMock(side_effect=ConnectionError("down")))
    monkeypatch.setattr(graph_buckets, "visible_records", AsyncMock(side_effect=lambda _k, _c, rows, *_a: rows))
    monkeypatch.setattr(graph_buckets, "record_page", lambda *_: None)

    built = await graph_buckets.build_bucket_sections(records, object(), object(), limit=50)

    sections = {entry["key"]: entry for entry in built["sections"]}
    assert sections["code"]["failed"] is True and sections["code"]["total"] is None
    assert sections["docs"]["total"] == 1
