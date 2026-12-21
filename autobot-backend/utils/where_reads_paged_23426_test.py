# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23426: the where-scoped Chroma reads page through ``utils/chroma_paging``; each keeps its ``where``/``include``.

Every test uses the paged-contract fake (``tests/fixtures/paged_collection.py``): a read without
``limit``/``offset`` fails, rows are sliced by them, and a failure can be raised mid-scan.  The page size is
patched to 3, so 7 rows end on a short page, 6 on an exact multiple (trailing empty read, no duplicated
row) and 0 on an empty collection.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import memory.ownership_reassign as reassign
import memory.transparency as transparency
from memory.verbatim_store import VerbatimStore
from services.knowledge.doc_index_orphans import _ids_for, drop_stale_chunks, existing_ids
from services.knowledge.lineage_service import LineageService
from tests.fixtures.paged_collection import PagedCollection
from utils import chroma_paging

PAGE = 3
SIZES = [7, 6, 0]


@pytest.fixture(autouse=True)
def _small_pages(monkeypatch):
    monkeypatch.setattr(chroma_paging, "METADATA_PAGE_SIZE", PAGE)


def _offsets(total: int) -> list[int]:
    """The offsets a paged scan of ``total`` rows reads: a short or empty page ends it."""
    return [PAGE * k for k in range(total // PAGE + 1)]


def _rows(total: int, **meta):
    return [(f"id{i}", {"n": i, **meta}, f"doc{i}") for i in range(total)]


# --- memory/transparency.py: _list_verbatim, _list_trajectory --------------------------------------------------


def _wire_transparency(monkeypatch, name, collection):
    store = SimpleNamespace(_get_collection=AsyncMock(return_value=collection))
    monkeypatch.setattr(transparency, "_bootstrap", lambda: None)
    monkeypatch.setattr(transparency, name, AsyncMock(return_value=store))


@pytest.mark.asyncio
@pytest.mark.parametrize("total", SIZES)
async def test_list_verbatim_pages_and_keeps_its_where(monkeypatch, total):
    rows = _rows(total, user_id="u1") + [("other", {"user_id": "u2"}, "x")]
    col = PagedCollection(rows, is_async=True)
    _wire_transparency(monkeypatch, "get_verbatim_store", col)

    items = await transparency._list_verbatim("u1")

    assert [i["memory_id"] for i in items] == [f"id{i}" for i in range(total)]
    assert all(
        c["where"] == {"user_id": {"$eq": "u1"}} and c["include"] == ["documents", "metadatas"] for c in col.calls
    )
    assert col.offsets() == _offsets(total)


@pytest.mark.asyncio
@pytest.mark.parametrize("total", SIZES)
async def test_list_trajectory_pages_and_keeps_its_where(monkeypatch, total):
    col = PagedCollection(_rows(total, agent_id="a1"), is_async=True)
    _wire_transparency(monkeypatch, "get_trajectory_store", col)

    items = await transparency._list_trajectory("a1")

    assert len(items) == total
    assert all(c["where"] == {"agent_id": {"$eq": "a1"}} for c in col.calls)
    assert col.offsets() == _offsets(total)


@pytest.mark.asyncio
async def test_list_verbatim_failure_mid_scan_returns_empty_as_before(monkeypatch):
    col = PagedCollection(_rows(7, user_id="u1"), is_async=True, fail_at_call=2)
    _wire_transparency(monkeypatch, "get_verbatim_store", col)
    assert await transparency._list_verbatim("u1") == []


# --- memory/ownership_reassign.py: scan to completion, THEN update ------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("total", SIZES)
async def test_chroma_store_reassign_scans_every_page_then_updates_once(total):
    col = PagedCollection(_rows(total, user_id="old") + [("keep", {"user_id": "other"}, "")], is_async=True)
    store = SimpleNamespace(_get_collection=AsyncMock(return_value=col))

    count = await reassign._reassign_chroma_store("verbatim", AsyncMock(return_value=store), "user_id", "old", "new")

    assert count == total
    assert col.offsets() == _offsets(total)
    if total:
        (update,) = col.updated
        assert update["ids"] == [f"id{i}" for i in range(total)]
        assert all(m["user_id"] == "new" for m in update["metadatas"])
    else:
        assert col.updated == []


@pytest.mark.asyncio
async def test_kb_facts_reassign_pages_and_keeps_its_where():
    col = PagedCollection(_rows(7, owner_id="old"), is_async=True)

    assert await reassign._reassign_kb_facts_chroma(col, "owner_id", "old", "new") == 7

    assert all(c["where"] == {"owner_id": {"$eq": "old"}} and c["include"] == ["metadatas"] for c in col.calls)
    assert len(col.updated[0]["ids"]) == 7 and len(col.updated) == 1


@pytest.mark.asyncio
async def test_a_failure_mid_scan_updates_nothing():
    col = PagedCollection(_rows(7, user_id="old"), is_async=True, fail_at_call=2)
    store = SimpleNamespace(_get_collection=AsyncMock(return_value=col))
    with pytest.raises(ConnectionError):
        await reassign._reassign_chroma_store("verbatim", AsyncMock(return_value=store), "user_id", "old", "new")
    assert col.updated == []


# --- memory/verbatim_store.py: delete_session counts every page before it deletes ---------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("total", SIZES)
async def test_delete_session_counts_every_page_then_deletes_by_where(total):
    col = PagedCollection(_rows(total, session_id="s1") + [("o", {"session_id": "s2"}, "")], is_async=True)
    store = VerbatimStore()
    store._collection = col

    assert await store.delete_session("s1") == total

    assert col.offsets() == _offsets(total)
    assert col.deleted == ([{"session_id": {"$eq": "s1"}}] if total else [])


@pytest.mark.asyncio
async def test_delete_session_failure_mid_scan_deletes_nothing():
    store = VerbatimStore()
    store._collection = PagedCollection(_rows(7, session_id="s1"), is_async=True, fail_at_call=2)
    with pytest.raises(ConnectionError):
        await store.delete_session("s1")
    assert store._collection.deleted == []


# --- services/knowledge/lineage_service.py: get_entity_history -----------------------------------------------------


def _history_rows(total: int):
    return [(f"v{i}", {"entity_id": "e1", "lineage_version": total - i}, f"content {i}") for i in range(total)]


@pytest.mark.asyncio
@pytest.mark.parametrize("total", SIZES)
async def test_entity_history_spans_pages_and_sorts_ascending(total):
    col = PagedCollection(_history_rows(total), is_async=True)

    async def factory(name):
        return col

    history = await LineageService(MagicMock(), factory).get_entity_history("e1")

    assert [v["lineage_version"] for v in history] == list(range(1, total + 1))
    assert all(c["where"] == {"entity_id": "e1"} for c in col.calls)
    assert col.offsets() == _offsets(total)


@pytest.mark.asyncio
async def test_entity_history_failure_mid_scan_raises():
    """A failed read is not an empty history (it would let a caller re-issue version 1)."""
    col = PagedCollection(_history_rows(7), is_async=True, fail_at_call=2)

    async def factory(name):
        return col

    with pytest.raises(ConnectionError):
        await LineageService(MagicMock(), factory).get_entity_history("e1")


@pytest.mark.asyncio
async def test_stamp_entity_version_writes_nothing_when_the_history_read_fails():
    col = PagedCollection(_history_rows(7), is_async=True, fail_at_call=2)
    col.upsert = AsyncMock()

    async def factory(name):
        return col

    await LineageService(MagicMock(), factory).stamp_entity_version("e1", "body", {}, "run-1", "live")

    col.upsert.assert_not_awaited()


# --- services/knowledge/doc_index_orphans.py: the file's ids ------------------------------------------------------


GATHER_PAGE = 500  # ``get_all_paginated``'s page size (the SQLite 999-variable limit, #1361)
GATHER_SIZES = [1201, 1000, 0]  # a short last page, an exact multiple of the page, an empty collection


@pytest.mark.parametrize("total", GATHER_SIZES)
def test_ids_for_a_file_spans_pages(total):
    rows = [(f"id{i}", {"file_path": "a.md", "index_run": "r1"}, "") for i in range(total)]
    col = PagedCollection(rows + [("x", {"file_path": "b.md"}, "")])

    assert existing_ids(col, "a.md") == {f"id{i}" for i in range(total)}
    assert _ids_for(col, "a.md", "r1") == {f"id{i}" for i in range(total)}
    assert _ids_for(col, "a.md", "never-written") == set()
    assert all(c["where"] == {"file_path": "a.md"} for c in col.calls)
    per_scan = [GATHER_PAGE * k for k in range(total // GATHER_PAGE + 1)]
    assert col.offsets() == per_scan * 3  # three scans: existing_ids and the two _ids_for calls


@pytest.mark.asyncio
async def test_drop_stale_chunks_scans_the_whole_file_before_it_deletes():
    rows = [(f"old{i}", {"file_path": "a.md", "index_run": "r0"}, "") for i in range(6)]
    rows += [("new0", {"file_path": "a.md", "index_run": "r1"}, "")]
    col = PagedCollection(rows)

    dropped = await drop_stale_chunks(col, "a.md", {f"old{i}" for i in range(6)}, "r1", [])

    assert dropped == 6
    assert sorted(col.deleted[0]) == [f"old{i}" for i in range(6)]
    assert col.offsets() == [0]  # 7 rows fit one 500-row page


def test_ids_for_a_file_failure_mid_scan_raises_as_before():
    col = PagedCollection([(f"id{i}", {"file_path": "a.md"}, "") for i in range(1200)], fail_at_call=2)
    with pytest.raises(ConnectionError):
        existing_ids(col, "a.md")


# --- knowledge/summary_search.py: drill_down's children ------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("total", SIZES)
async def test_drill_down_children_span_pages_and_keep_the_quarantine_filter(total):
    from uuid import uuid4

    from knowledge.summary_search import SummarySearchService

    summary_id = str(uuid4())
    parent = (summary_id, {"level": "section"}, "Parent")
    children = [(f"c{i}", {"level": "chunk", "parent_summary_id": summary_id}, f"Child {i}") for i in range(total)]
    col = PagedCollection([parent, *children], is_async=True, filter_where=False)
    client = SimpleNamespace(get_collection=AsyncMock(return_value=col))

    result = await SummarySearchService(client).drill_down(summary_id)

    assert len(result["children"]) == total + 1  # the unfiltered fake returns the parent row too
    where_reads = [c for c in col.calls if "ids" not in c]
    assert [c["offset"] for c in where_reads] == _offsets(total + 1)
    assert all("parent_summary_id" in str(c["where"]) and "$ne" in str(c["where"]) for c in where_reads)


# --- knowledge/vector_repair.py: has_reachable_vector --------------------------------------------------------------


@pytest.mark.parametrize("empty_rows", [7, 6])
def test_a_reachable_vector_behind_many_empty_rows_is_found_on_a_later_page(monkeypatch, empty_rows):
    from knowledge import vector_repair

    monkeypatch.setattr(vector_repair, "SCAN_PAGE_SIZE", PAGE)
    rows = [(f"e{i}", {"document_id": "f1"}, "") for i in range(empty_rows)] + [("real", {"document_id": "f1"}, "text")]
    col = PagedCollection(rows)

    assert vector_repair.has_reachable_vector(col, "f1") is True
    assert col.offsets()[0] == 0 and col.offsets()[-1] == PAGE * (empty_rows // PAGE)


def test_no_reachable_vector_scans_every_page_for_both_keys(monkeypatch):
    from knowledge import vector_repair

    monkeypatch.setattr(vector_repair, "SCAN_PAGE_SIZE", PAGE)
    col = PagedCollection([(f"e{i}", {"document_id": "f1", "ref_doc_id": "f1"}, "") for i in range(6)])

    assert vector_repair.has_reachable_vector(col, "f1") is False
    where_reads = [c for c in col.calls if "ids" not in c]
    assert sorted({str(c["where"]) for c in where_reads}) == ["{'document_id': 'f1'}", "{'ref_doc_id': 'f1'}"]
    assert [c["offset"] for c in where_reads] == [0, 3, 6, 0, 3, 6]


def test_has_reachable_vector_failure_mid_scan_raises_as_before(monkeypatch):
    from knowledge import vector_repair

    monkeypatch.setattr(vector_repair, "SCAN_PAGE_SIZE", PAGE)
    col = PagedCollection([(f"e{i}", {"document_id": "f1"}, "") for i in range(7)], fail_at_call=3)
    with pytest.raises(ConnectionError):
        vector_repair.has_reachable_vector(col, "f1")


# --- utils/chroma_paging.py: gather_pages; utils/chromadb_client.py: get_all_paginated ----------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("total", SIZES)
async def test_gather_pages_returns_one_get_shaped_mapping(total):
    col = PagedCollection(_rows(total), is_async=True)

    merged = await chroma_paging.gather_pages(col.get, include=["documents", "metadatas"])

    assert merged["ids"] == [f"id{i}" for i in range(total)]
    assert merged["documents"] == [f"doc{i}" for i in range(total)]
    assert [m["n"] for m in merged["metadatas"]] == list(range(total))
    assert col.offsets() == _offsets(total)


@pytest.mark.asyncio
async def test_an_empty_gather_still_carries_every_requested_field():
    """Callers index ``result["metadatas"]`` on an empty collection as they did on an empty ``get``."""
    empty = PagedCollection([], is_async=True)
    assert await chroma_paging.gather_pages(empty.get, include=["documents"]) == {"ids": [], "documents": []}
    assert await chroma_paging.gather_pages(empty.get, include=[]) == {"ids": []}
    assert set(await chroma_paging.gather_pages(empty.get)) == {"ids", "documents", "metadatas"}


@pytest.mark.parametrize("total", GATHER_SIZES)
def test_get_all_paginated_merges_every_page_in_order(total):
    from utils.chromadb_client import get_all_paginated

    col = PagedCollection(_rows(total, k="v") + [("x", {"k": "other"}, "")])

    merged = get_all_paginated(col, where={"k": "v"})

    assert merged["ids"] == [f"id{i}" for i in range(total)]
    assert [m["n"] for m in merged["metadatas"]] == list(range(total))
    assert set(merged) == {"ids", "metadatas"}  # include defaults to ["metadatas"]
    assert [c["offset"] for c in col.calls] == [GATHER_PAGE * k for k in range(total // GATHER_PAGE + 1)]
    assert all(c["limit"] == GATHER_PAGE and c["where"] == {"k": "v"} for c in col.calls)


def test_get_all_paginated_empty_shape_keeps_every_field_callers_read():
    """Pins the new empty shape, ``ids`` plus each requested field as ``[]``, which every caller reads by key."""
    from utils.chromadb_client import get_all_paginated

    empty = PagedCollection([])
    assert get_all_paginated(empty) == {"ids": [], "metadatas": []}
    assert get_all_paginated(empty, include=["documents", "metadatas"]) == {"ids": [], "documents": [], "metadatas": []}
    assert get_all_paginated(empty, where={"a": 1}, include=[]) == {"ids": []}


def test_get_all_paginated_keeps_a_none_field_as_an_empty_list_and_page_size_override():
    from utils.chromadb_client import get_all_paginated

    class _Pages:
        def get(self, limit, offset, where=None, include=None):
            rows = [("a", None), ("b", None), ("c", None)][offset : offset + limit]
            return {"ids": [r[0] for r in rows], "metadatas": [{} for _ in rows], "embeddings": None}

    assert get_all_paginated(_Pages(), page_size=2) == {
        "ids": ["a", "b", "c"],
        "metadatas": [{}, {}, {}],
        "embeddings": [],
    }


def test_get_all_paginated_failure_mid_scan_raises_as_before():
    from utils.chromadb_client import get_all_paginated

    with pytest.raises(ConnectionError):
        get_all_paginated(PagedCollection(_rows(1200), fail_at_call=2))
