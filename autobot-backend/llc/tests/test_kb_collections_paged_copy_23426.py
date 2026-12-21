# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23426: archive and merge copy a collection page by page; the original is deleted only after every page."""

import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from llc.kb import collections as module
from llc.kb.collections import KbCollectionManager

TOTAL = 5
ENTITY = uuid.UUID("00000000-0000-0000-0000-000000000001")
PROJECT = uuid.UUID("00000000-0000-0000-0000-000000000002")


class _Source:
    """A Chroma-like async collection that refuses any read without ``limit`` and ``offset``."""

    def __init__(self):
        self.calls = []

    async def get(self, **kwargs):
        self.calls.append(kwargs)
        assert kwargs["limit"] is not None and kwargs["offset"] is not None, "unbounded read"
        lo, hi = kwargs["offset"], min(TOTAL, kwargs["offset"] + kwargs["limit"])
        return {
            "ids": [f"d{i}" for i in range(lo, hi)],
            "documents": [f"t{i}" for i in range(lo, hi)],
            "metadatas": [{"n": i} for i in range(lo, hi)],
            "embeddings": [[float(i)] for i in range(lo, hi)],
        }


class _DestinationState:
    """A destination collection whose ``add`` mirrors the pinned chromadb (1.5.9, constraints/shared.txt).

    An id that already exists is skipped, never overwritten and not an error: ``chromadb/api/__init__.py:176`` and
    ``chromadb/api/async_api.py:129`` ("If (some) ids already exist, only the new embeddings will be added"); the
    per-id decision itself is in the compiled core behind ``chromadb/api/rust.py:484`` (``bindings.add``), which
    is not readable source. Duplicate ids inside ONE call raise ``DuplicateIDError`` (``chromadb/api/types.py:1039``).
    """

    def __init__(self, events, fail_on_call=None):
        self.store = {}
        self.added = []
        self.events = events
        self.fail_on_call = fail_on_call
        self.calls = 0

    async def get(self, ids, include):
        return {"ids": [i for i in ids if i in self.store]}

    async def write(self, **kwargs):
        self.calls += 1
        if self.fail_on_call == self.calls:
            raise RuntimeError("write failed")
        assert len(set(kwargs["ids"])) == len(kwargs["ids"]), "DuplicateIDError: ids repeat within one add"
        self.added.append(kwargs)
        self.events.append("add")
        for n, row_id in enumerate(kwargs["ids"]):
            row = (kwargs["documents"][n], kwargs["metadatas"][n], kwargs["embeddings"][n])
            self.store.setdefault(row_id, row)


def _Destination(events, fail_on_call=None):
    """The collection the code under test writes to: ``add`` is wired to the recording state, kept on ``.state``."""
    state = _DestinationState(events, fail_on_call)
    dst = MagicMock()
    dst.state = state
    dst.store, dst.added = state.store, state.added
    dst.get = AsyncMock(side_effect=state.get)
    dst.add = AsyncMock(side_effect=state.write)
    return dst


def _kb(src, dst, events):
    chroma = AsyncMock()
    chroma.get_collection = AsyncMock(return_value=src)
    chroma.create_collection = AsyncMock(return_value=dst)
    chroma.get_or_create_collection = AsyncMock(return_value=dst)
    chroma.delete_collection = AsyncMock(side_effect=lambda name: events.append("delete"))
    kb = MagicMock()
    kb._async_chroma_client = chroma
    return kb, chroma


def _rows(dst):
    return [
        (i, d, m, e)
        for call in dst.added
        for i, d, m, e in zip(call["ids"], call["documents"], call["metadatas"], call["embeddings"])
    ]


@pytest.fixture(autouse=True)
def small_pages(monkeypatch):
    monkeypatch.setattr(module, "EMBEDDING_PAGE_SIZE", 2)


@pytest.mark.asyncio
async def test_archive_of_a_source_bigger_than_one_page_copies_everything_then_deletes():
    events, src = [], _Source()
    dst = _Destination(events)
    kb, chroma = _kb(src, dst, events)
    with patch("knowledge.get_knowledge_base", AsyncMock(return_value=kb)):
        await KbCollectionManager().archive_collection("sprint", ENTITY)
    assert _rows(dst) == [(f"d{i}", f"t{i}", {"n": i}, [float(i)]) for i in range(TOTAL)]
    assert [c["offset"] for c in src.calls] == [0, 2, 4]
    assert all(c["limit"] == 2 for c in src.calls)
    assert dst.add.await_count == 3
    assert events == ["add", "add", "add", "delete"], "the delete comes after the last page, never before"


@pytest.mark.asyncio
async def test_archive_never_deletes_the_original_when_a_page_fails():
    events, src = [], _Source()
    dst = _Destination(events, fail_on_call=2)
    kb, chroma = _kb(src, dst, events)
    with patch("knowledge.get_knowledge_base", AsyncMock(return_value=kb)):
        with pytest.raises(RuntimeError, match="write failed"):
            await KbCollectionManager().archive_collection("sprint", ENTITY)
    chroma.delete_collection.assert_not_called()
    assert events == ["add"]


@pytest.mark.asyncio
async def test_merge_of_a_source_bigger_than_one_page_copies_everything_with_limited_reads():
    events, src = [], _Source()
    dst = _Destination(events)
    kb, _ = _kb(src, dst, events)
    with patch("knowledge.get_knowledge_base", AsyncMock(return_value=kb)):
        await KbCollectionManager().merge_collection("sprint", ENTITY, "project", PROJECT)
    assert _rows(dst) == [(f"d{i}", f"t{i}", {"n": i}, [float(i)]) for i in range(TOTAL)]
    assert [c["offset"] for c in src.calls] == [0, 2, 4]
    assert all(c["limit"] == 2 and "embeddings" in c["include"] for c in src.calls)


@pytest.mark.asyncio
async def test_merge_of_an_empty_source_writes_nothing():
    events, src = [], _Source()
    dst = _Destination(events)
    kb, _ = _kb(src, dst, events)
    with patch.object(type(src), "get", AsyncMock(return_value={"ids": []})):
        with patch("knowledge.get_knowledge_base", AsyncMock(return_value=kb)):
            await KbCollectionManager().merge_collection("sprint", ENTITY, "project", PROJECT)
    assert dst.added == []


def _added_ids(dst):
    return [row_id for call in dst.added for row_id in call["ids"]]


async def _merge(kb):
    with patch("knowledge.get_knowledge_base", AsyncMock(return_value=kb)):
        await KbCollectionManager().merge_collection("sprint", ENTITY, "project", PROJECT)


@pytest.mark.asyncio
async def test_a_retry_after_a_mid_copy_failure_adds_only_the_missing_rows():
    events, src = [], _Source()
    dst = _Destination(events, fail_on_call=2)
    kb, _ = _kb(src, dst, events)
    with pytest.raises(RuntimeError, match="Failed to merge"):
        await _merge(kb)
    assert _added_ids(dst) == ["d0", "d1"], "page one landed before the failure"
    dst.state.fail_on_call = None
    await _merge(kb)
    assert _added_ids(dst) == ["d0", "d1", "d2", "d3", "d4"], "the retry re-added nothing already copied"
    assert sorted(dst.store) == [f"d{i}" for i in range(TOTAL)]


@pytest.mark.asyncio
async def test_a_destination_row_that_collides_with_a_source_row_keeps_its_content():
    events, src = [], _Source()
    dst = _Destination(events)
    dst.store["d1"] = ("kept text", {"kept": True}, [9.9])
    kb, _ = _kb(src, dst, events)
    await _merge(kb)
    assert dst.store["d1"] == ("kept text", {"kept": True}, [9.9]), "an existing row is never overwritten"
    assert "d1" not in _added_ids(dst)
    assert sorted(_added_ids(dst)) == ["d0", "d2", "d3", "d4"]


@pytest.mark.asyncio
async def test_a_fully_present_page_adds_nothing_and_an_archive_retry_still_deletes_once():
    events, src = [], _Source()
    dst = _Destination(events)
    kb, chroma = _kb(src, dst, events)
    with patch("knowledge.get_knowledge_base", AsyncMock(return_value=kb)):
        await KbCollectionManager().archive_collection("sprint", ENTITY)
        added_once = len(dst.added)
        await _copy_again(src, dst)
    assert len(dst.added) == added_once, "copying the same source again adds nothing"
    assert events.count("delete") == 1


async def _copy_again(src, dst):
    await module._copy_pages(src, dst)


def test_missing_rows_names_a_column_shorter_than_ids():
    page = {"ids": ["a", "b", "c"], "documents": ["x", "y"], "metadatas": [{}, {}, {}]}
    with pytest.raises(ValueError, match="documents"):
        module._missing_rows(page, set())
