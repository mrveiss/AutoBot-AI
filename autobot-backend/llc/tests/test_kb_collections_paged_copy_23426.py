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


class _Destination:
    def __init__(self, events, fail_on_call=None):
        self.added = []
        self.events = events
        self.fail_on_call = fail_on_call

    async def add(self, **kwargs):
        if self.fail_on_call is not None and len(self.added) + 1 == self.fail_on_call:
            raise RuntimeError("write failed")
        self.added.append(kwargs)
        self.events.append("add")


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
    with (
        patch.object(module, "EMBEDDING_PAGE_SIZE", 2),
        patch.object(type(src), "get", AsyncMock(return_value={"ids": []})),
    ):
        with patch("knowledge.get_knowledge_base", AsyncMock(return_value=kb)):
            await KbCollectionManager().merge_collection("sprint", ENTITY, "project", PROJECT)
    assert dst.added == []
