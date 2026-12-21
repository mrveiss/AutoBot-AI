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
from tests.fixtures.paged_collection import PagedCollection

TOTAL = 5
ENTITY = uuid.UUID("00000000-0000-0000-0000-000000000001")
PROJECT = uuid.UUID("00000000-0000-0000-0000-000000000002")


def _source():
    """The collection being copied: ``TOTAL`` rows with embeddings, the paged-read contract enforced."""
    return PagedCollection([(f"d{i}", {"n": i}, f"t{i}", [float(i)]) for i in range(TOTAL)], is_async=True)


def _destination(events, fail_at_add=None):
    """The collection written to, with the pinned chromadb ``add`` semantics (see ``PagedCollection``)."""
    return PagedCollection([], is_async=True, fail_at_add=fail_at_add, events=events)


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
    events, src = [], _source()
    dst = _destination(events)
    kb, chroma = _kb(src, dst, events)
    with patch("knowledge.get_knowledge_base", AsyncMock(return_value=kb)):
        await KbCollectionManager().archive_collection("sprint", ENTITY)
    assert _rows(dst) == [(f"d{i}", f"t{i}", {"n": i}, [float(i)]) for i in range(TOTAL)]
    assert src.offsets() == [0, 2, 4]
    assert all(c["limit"] == 2 for c in src.calls)
    assert len(dst.added) == 3
    assert events == ["add", "add", "add", "delete"], "the delete comes after the last page, never before"


@pytest.mark.asyncio
async def test_archive_never_deletes_the_original_when_a_page_fails():
    events, src = [], _source()
    dst = _destination(events, fail_at_add=2)
    kb, chroma = _kb(src, dst, events)
    with patch("knowledge.get_knowledge_base", AsyncMock(return_value=kb)):
        with pytest.raises(RuntimeError, match="write failed"):
            await KbCollectionManager().archive_collection("sprint", ENTITY)
    chroma.delete_collection.assert_not_called()
    assert events == ["add"]
    assert len(dst.added) == 1, "the failed second page is not recorded as written"


@pytest.mark.asyncio
async def test_merge_of_a_source_bigger_than_one_page_copies_everything_with_limited_reads():
    events, src = [], _source()
    dst = _destination(events)
    kb, _ = _kb(src, dst, events)
    with patch("knowledge.get_knowledge_base", AsyncMock(return_value=kb)):
        await KbCollectionManager().merge_collection("sprint", ENTITY, "project", PROJECT)
    assert _rows(dst) == [(f"d{i}", f"t{i}", {"n": i}, [float(i)]) for i in range(TOTAL)]
    assert src.offsets() == [0, 2, 4]
    assert all(c["limit"] == 2 and "embeddings" in c["include"] for c in src.calls)


@pytest.mark.asyncio
async def test_merge_of_an_empty_source_writes_nothing():
    events, src = [], _source()
    dst = _destination(events)
    kb, _ = _kb(src, dst, events)
    src.rows = []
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
    events, src = [], _source()
    dst = _destination(events, fail_at_add=2)
    kb, _ = _kb(src, dst, events)
    with pytest.raises(RuntimeError, match="Failed to merge"):
        await _merge(kb)
    assert _added_ids(dst) == ["d0", "d1"], "page one landed before the failure"
    dst.fail_at_add = None
    await _merge(kb)
    assert _added_ids(dst) == ["d0", "d1", "d2", "d3", "d4"], "the retry re-added nothing already copied"
    assert sorted(r[0] for r in dst.rows) == [f"d{i}" for i in range(TOTAL)]


@pytest.mark.asyncio
async def test_a_destination_row_that_collides_with_a_source_row_keeps_its_content():
    events, src = [], _source()
    dst = _destination(events)
    dst.rows.append(("d1", {"kept": True}, "kept text", [9.9]))
    kb, _ = _kb(src, dst, events)
    await _merge(kb)
    assert ("d1", {"kept": True}, "kept text", [9.9]) in dst.rows, "an existing row is never overwritten"
    assert [r for r in dst.rows if r[0] == "d1"] == [("d1", {"kept": True}, "kept text", [9.9])]
    assert "d1" not in _added_ids(dst)
    assert sorted(_added_ids(dst)) == ["d0", "d2", "d3", "d4"]


@pytest.mark.asyncio
async def test_a_fully_present_page_adds_nothing_and_an_archive_retry_still_deletes_once():
    events, src = [], _source()
    dst = _destination(events)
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
