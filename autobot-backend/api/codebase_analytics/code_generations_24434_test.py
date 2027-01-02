# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A full run writes a new code collection and switches to it only when it completed (#24434).

The real naming, pointer, switch and removal code runs against a client whose collections get, upsert and delete.
The fake cannot show that ChromaDB frees the entries of a deleted collection.
"""

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from api.codebase_analytics import (
    chromadb_storage,
    collection_retirement,
    index_fence,
    legacy_removal,
    run_status,
    scanner,
    source_storage,
    storage,
)
from knowledge import code_generations, graph_buckets
from tests.fixtures.paged_collection import PagedCollection

SID_A = "0a1b2c3d-0000-4000-8000-00000000000a"
SID_B = "0a1b2c3d-0000-4000-8000-00000000000b"
LEGACY = code_generations.LEGACY_COLLECTION
FOLDER = "root-0123456789abcdef"


class _GenerationCollection(PagedCollection):
    """The paged fake, plus ``upsert`` (insert or replace) and ``count``."""

    def __init__(self, name: str):
        super().__init__(is_async=True)
        self.name = name

    async def upsert(self, ids, documents=None, metadatas=None, embeddings=None):
        kept = [r for r in self.rows if r[0] not in set(ids)]
        self.rows = kept + [(i, dict(metadatas[n]), documents[n] if documents else "") for n, i in enumerate(ids)]

    async def count(self) -> int:
        return len(self.rows)


class _GenerationClient:
    def __init__(self):
        self.collections: dict[str, _GenerationCollection] = {}

    async def get_or_create_collection(self, name, metadata=None):
        return self.collections.setdefault(name, _GenerationCollection(name))

    async def get_collection(self, name):
        if name not in self.collections:
            raise ValueError(f"no such collection: {name}")
        return self.collections[name]

    async def get_collection_or_none(self, name):
        return self.collections.get(name)

    async def list_collections(self):
        return list(self.collections.values())

    async def delete_collection(self, name):
        del self.collections[name]

    def generations(self, source_id: str) -> list[str]:
        parsed = {n: code_generations.parse_generation_name(n) for n in self.collections}
        return sorted(n for n, p in parsed.items() if p and p[0] == source_id)


@pytest.fixture
def client(monkeypatch):
    fake = _GenerationClient()
    monkeypatch.setattr("knowledge.backends.get_async_default_client", AsyncMock(return_value=fake))
    monkeypatch.setattr(storage, "get_async_default_client", AsyncMock(return_value=fake))
    monkeypatch.setattr(legacy_removal, "propose_legacy_removal_logged", AsyncMock())
    # This run holds its claim: ownership is confirmed and every in-flight mark is accepted.
    monkeypatch.setattr(index_fence, "run_ownership", AsyncMock(return_value=True))
    owned = MagicMock(eval=AsyncMock(return_value=1), zrem=AsyncMock())
    monkeypatch.setattr(index_fence, "claim_redis", AsyncMock(return_value=owned))
    yield fake
    code_generations._RUN_GENERATION.set(None)
    index_fence._current.set(None)


def _indexed_row(row_id: str, source_id: str) -> tuple:
    return [row_id], [row_id], [{"type": "function", "source_id": source_id}]


async def _write_run(source_id: str, *row_ids: str, complete: bool = True, run_id: str = "task") -> str:
    """One full run through the real recreate and switch; returns the collection it wrote."""
    index_fence.bind_run(source_id, None, run_id)
    collection = await chromadb_storage._recreate_chromadb_collection("task", source_id)
    for row_id in row_ids:
        await collection.upsert(*_indexed_row(row_id, source_id))
    if complete:
        await collection_retirement.switch_to_run_generation(source_id)
        await collection_retirement.retire_superseded(source_id)
    code_generations._RUN_GENERATION.set(None)  # the run's process ends
    return collection.name


async def _read_ids(source_id: str) -> list[str]:
    collection = await storage.get_code_collection_async(source_id)
    got = await collection.get(where={"source_id": source_id}, limit=100, offset=0, include=[])
    return sorted(got["ids"])


async def test_repeated_full_runs_do_not_grow_the_index(client):
    first = await _write_run(SID_A, "f1", "f2")
    assert await _read_ids(SID_A) == ["f1", "f2"]

    second = await _write_run(SID_A, "f1", "f2")
    assert second != first
    assert client.generations(SID_A) == sorted([first, second])  # the replaced one stays for one run
    assert await client.collections[second].count() == 2

    third = await _write_run(SID_A, "f1", "f2")
    assert client.generations(SID_A) == sorted([second, third])
    assert await _read_ids(SID_A) == ["f1", "f2"]


async def test_a_killed_run_changes_nothing_and_the_next_run_removes_its_leftover(client):
    good = await _write_run(SID_A, "f1", "f2")
    killed = await _write_run(SID_A, "half", complete=False)

    assert await _read_ids(SID_A) == ["f1", "f2"]

    newest = await _write_run(SID_A, "f1")
    assert killed not in client.collections
    assert client.generations(SID_A) == sorted([good, newest])


async def test_a_run_that_lost_its_claim_switches_nothing(client, monkeypatch):
    await _write_run(SID_A, "f1")
    unfinished = await _write_run(SID_A, "other", complete=False)
    index_fence.bind_run(SID_A, None, "task")
    code_generations.set_run_generation(SID_A, unfinished)
    # The claim is another run's now: the guarded mark of the pointer write is refused.
    refusing = MagicMock(eval=AsyncMock(return_value=None))
    monkeypatch.setattr(index_fence, "claim_redis", AsyncMock(return_value=refusing))

    with pytest.raises(index_fence.IndexLeaseLost):
        await collection_retirement.switch_to_run_generation(SID_A)

    code_generations._RUN_GENERATION.set(None)
    assert await _read_ids(SID_A) == ["f1"]


async def test_outside_a_claim_no_generation_is_removed(client):
    old = await _write_run(SID_A, "f1")
    await _write_run(SID_A, "f1")
    index_fence._current.set(None)
    code_generations.set_run_generation(SID_A, code_generations.generation_name(SID_A))

    await collection_retirement.switch_to_run_generation(SID_A)
    await collection_retirement.retire_superseded(SID_A)

    assert old in client.collections


async def test_an_old_installation_reads_the_shared_collection_until_a_source_moves(client):
    legacy = await client.get_or_create_collection(LEGACY)
    await legacy.upsert(*_indexed_row("old-a", SID_A))
    await legacy.upsert(*_indexed_row("old-b", SID_B))

    assert await _read_ids(SID_A) == ["old-a"]

    await _write_run(SID_A, "new-a")

    assert await _read_ids(SID_A) == ["new-a"]
    assert await _read_ids(SID_B) == ["old-b"]
    assert await legacy.count() == 2  # nothing of the old collection was removed


async def test_the_graph_shows_each_source_once_during_the_move(client, monkeypatch):
    legacy = await client.get_or_create_collection(LEGACY)
    await legacy.upsert(*_indexed_row("old-a", SID_A))
    await legacy.upsert(*_indexed_row("old-b", SID_B))
    await _write_run(SID_A, "new-a")
    unread = await _write_run(SID_A, "half", complete=False)
    monkeypatch.setattr(graph_buckets, "visible_records", AsyncMock(side_effect=lambda _k, _c, rows, *_a: rows))
    monkeypatch.setattr(graph_buckets, "record_page", lambda *_: None)

    built = await graph_buckets.build_bucket_sections(client, object(), object(), limit=50)

    shown = sorted(n["id"].rsplit(":", 1)[1] for n in built["nodes"] if n["type"] == "bucket_record")
    assert shown == ["new-a", "old-b"]
    assert built["unmapped"] == []
    assert unread not in {n.get("collection") for n in built["nodes"]}


@pytest.mark.parametrize("source_id", ["src-1", "*", "", None, f"{SID_A}\n", SID_A.upper()])
async def test_an_id_that_cannot_be_named_exactly_is_refused_before_anything_is_touched(client, source_id):
    with pytest.raises(ValueError):
        await chromadb_storage._recreate_chromadb_collection("task", source_id)
    assert client.collections == {}


def test_a_generation_name_parses_back_to_its_source():
    for source_id in (SID_A, "root-0123456789abcdef"):
        name = code_generations.generation_name(source_id, "0000abcd")
        assert code_generations.parse_generation_name(name) == (source_id, "0000abcd")
        assert len(name) <= 63  # ChromaDB's limit on a collection name
    for other in (LEGACY, code_generations.RUNS_COLLECTION, "code_kb", "autobot_code_graph"):
        assert code_generations.parse_generation_name(other) is None


async def test_deleting_a_source_removes_its_generations_and_no_other(client):
    await _write_run(SID_A, "a1")
    await _write_run(SID_B, "b1")

    await collection_retirement.purge_source_generations(SID_A)

    assert client.generations(SID_A) == []
    assert await _read_ids(SID_B) == ["b1"]


async def test_removal_without_approval_reaches_only_the_sources_own_run_collections(client):
    kept = [LEGACY, code_generations.RUNS_COLLECTION, "code_kb", "autobot_code_graph", f"code_{SID_A}"]
    kept += [f"code_{SID_A}_g0000abcd_copy", code_generations.generation_name(SID_B)]
    for name in kept:
        await client.get_or_create_collection(name)

    for _ in range(3):  # the third run removes the first one's collection
        await _write_run(SID_A, "a1")
    assert set(kept) <= set(client.collections)

    await collection_retirement.purge_source_generations(SID_A)
    assert set(client.collections) == set(kept)


class _SyncCodeStore:
    """The sync client of the same rows, as the leased delete uses it."""

    def __init__(self, fake: _GenerationClient):
        self.fake = fake

    def get_collection(self, name):
        return PagedCollection(self.fake.collections[name].rows)

    def delete_collection(self, name):
        del self.fake.collections[name]


async def _old_installation(client, monkeypatch, on_lease=lambda: None):
    """SID_A's rows, one folder analysis and one run record in the old collection; SID_A and SID_B registered."""
    legacy = await client.get_or_create_collection(LEGACY)
    await legacy.upsert(*_indexed_row("old-a", SID_A))
    await legacy.upsert(*_indexed_row("folder", FOLDER))
    await legacy.upsert(["codebase_run_x"], ["record"], [{"type": "run_status", "latest_status": "completed"}])
    registered = AsyncMock(side_effect=lambda source_id: object() if source_id in (SID_A, SID_B) else None)
    monkeypatch.setattr(source_storage, "get_source", registered)
    monkeypatch.setattr("knowledge.backends.get_default_client", lambda **_: _SyncCodeStore(client))

    @contextmanager
    def lease(_name):
        on_lease()
        yield MagicMock(still_held=lambda: True)

    monkeypatch.setattr(collection_retirement, "delete_lease", lease)
    return legacy


async def test_the_old_collection_goes_only_when_no_source_reads_it_and_run_records_are_kept(client, monkeypatch):
    await _old_installation(client, monkeypatch)

    with pytest.raises(RuntimeError, match="still read"):
        await collection_retirement.remove_legacy_collection(1)
    assert LEGACY in client.collections

    await _write_run(SID_A, "a1")

    assert await collection_retirement.remove_legacy_collection(1) is True
    assert LEGACY not in client.collections
    kept = await client.collections[code_generations.RUNS_COLLECTION].get(ids=["codebase_run_x"], include=["metadatas"])
    assert kept["metadatas"][0]["latest_status"] == "completed"


async def test_folder_analyses_are_counted_and_more_than_approved_is_refused(client, monkeypatch):
    await _old_installation(client, monkeypatch)
    await _write_run(SID_A, "a1")

    assert (await collection_retirement.legacy_holdings(client)).folders == {FOLDER}
    with pytest.raises(RuntimeError, match="folder analyses"):
        await collection_retirement.remove_legacy_collection(0)
    assert LEGACY in client.collections


async def test_a_copy_never_overwrites_a_newer_run_record(client, monkeypatch):
    await _old_installation(client, monkeypatch)
    await _write_run(SID_A, "a1")
    runs = await client.get_or_create_collection(code_generations.RUNS_COLLECTION)
    await runs.upsert(["codebase_run_x"], ["record"], [{"type": "run_status", "latest_status": "failed"}])

    await collection_retirement.remove_legacy_collection(1)

    kept = await runs.get(ids=["codebase_run_x"], include=["metadatas"])
    assert kept["metadatas"][0]["latest_status"] == "failed"


async def test_a_source_that_wrote_there_meanwhile_stops_the_delete(client, monkeypatch):
    late = lambda: client.collections[LEGACY].rows.append(("late", {"source_id": SID_B}, ""))  # noqa: E731
    await _old_installation(client, monkeypatch, on_lease=late)
    await _write_run(SID_A, "a1")

    with pytest.raises(RuntimeError, match="meanwhile"):
        await collection_retirement.remove_legacy_collection(1)
    assert LEGACY in client.collections


async def test_a_failure_in_retirement_leaves_the_run_completed_and_the_pointer_new(client, monkeypatch):
    await _write_run(SID_A, "f1")
    await _write_run(SID_A, "f1")
    index_fence.bind_run(SID_A, None, "task")
    new = (await chromadb_storage._recreate_chromadb_collection("task", SID_A)).name
    for step in ("_save_task_to_redis_bound", "_verify_chromadb_storage", "_run_cross_file_rules"):
        monkeypatch.setattr(scanner, step, AsyncMock())
    monkeypatch.setattr(scanner, "_mark_task_completed_bound", MagicMock())
    recorded = AsyncMock()
    monkeypatch.setattr(scanner, "record_run_finished", recorded)
    removals = []

    async def lost_claim(name):
        removals.append(recorded.await_count)
        raise index_fence.IndexLeaseLost(name)

    monkeypatch.setattr(client, "delete_collection", lost_claim)

    await scanner._finish_run("task", "/folder", SID_A, {}, 0, MagicMock(), AsyncMock())

    recorded.assert_awaited_once_with(SID_A, "task", run_status.STATUS_COMPLETED, strict=True)
    assert removals == [1]  # tried, and only after the record
    assert await code_generations.live_name(client, SID_A) == new


@pytest.mark.parametrize("source_id", ["src-1", SID_A.upper()])
async def test_a_refused_id_keeps_its_cached_data(client, monkeypatch, source_id):
    clear = AsyncMock()
    monkeypatch.setattr(chromadb_storage, "INCREMENTAL_INDEXING_ENABLED", False)
    monkeypatch.setattr(chromadb_storage, "_clear_redis_codebase_cache", clear)

    with pytest.raises(ValueError):
        await chromadb_storage._initialize_chromadb_collection("task", AsyncMock(), MagicMock(), source_id=source_id)
    clear.assert_not_awaited()


async def _failed_after_completed(client, monkeypatch) -> dict:
    monkeypatch.setattr(run_status, "get_run_collection_async", storage.get_run_collection_async)
    monkeypatch.setattr(run_status, "_source_exists", AsyncMock(return_value=True))
    await run_status.record_run_finished(SID_A, "task", run_status.STATUS_COMPLETED)  # the run _write_run ran
    await run_status.record_run_started(SID_A, "run-2")
    await run_status.record_run_finished(SID_A, "run-2", run_status.STATUS_FAILED, "boom")
    return await run_status.describe_run_state(SID_A)


async def test_a_failed_run_says_the_last_complete_result_is_shown(client, monkeypatch):
    await _write_run(SID_A, "a1")

    state = await _failed_after_completed(client, monkeypatch)

    assert state["partial"] is True and state["shows_last_complete"] is True
    assert "last completed run" in state["reason"]


async def test_without_a_live_generation_nothing_is_claimed(client, monkeypatch):
    state = await _failed_after_completed(client, monkeypatch)

    assert state["partial"] is True and "shows_last_complete" not in state
    assert state["reason"] == "boom"


async def test_a_record_still_in_the_old_collection_is_read_from_there(client, monkeypatch):
    legacy = await client.get_or_create_collection(LEGACY)
    record = {"latest_run_id": "r0", "latest_status": "completed", "owner_source": SID_A}
    await legacy.upsert([run_status.run_record_id(SID_A)], ["record"], [record])
    monkeypatch.setattr(run_status, "get_run_collection_async", storage.get_run_collection_async)

    assert (await run_status.describe_run_state(SID_A))["run_id"] == "r0"


async def test_the_run_record_carries_the_mode_of_its_run(client, monkeypatch):
    await _write_run(SID_A, "a1")
    monkeypatch.setattr(run_status, "config", SimpleNamespace(codebase_index_incremental="true"))
    await _failed_after_completed(client, monkeypatch)
    monkeypatch.setattr(run_status, "config", SimpleNamespace(codebase_index_incremental=""))

    state = await run_status.describe_run_state(SID_A)  # the setting has changed since that run

    assert state["partial"] is True and "shows_last_complete" not in state
