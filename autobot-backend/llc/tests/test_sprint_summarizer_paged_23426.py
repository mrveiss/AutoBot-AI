# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23426: closing a sprint reads its collection in pages and never holds more than one page of vectors."""

import sys
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from llc.kb import sprint_summarizer as module
from llc.kb.sprint_summarizer import SprintKbSummarizer

TOTAL = 5
PAGE = 2
SRC = "sprint:xxx"


class _Col:
    """Source collection; ``events`` is shared with the destination so read/write interleaving is visible."""

    def __init__(self, events=None):
        self.calls = []
        self.events = events if events is not None else []

    async def get(self, **kwargs):
        self.calls.append(kwargs)
        assert kwargs["limit"] is not None and kwargs["offset"] is not None
        lo, hi = kwargs["offset"], min(TOTAL, kwargs["offset"] + kwargs["limit"])
        self.events.append(("read", lo, "embeddings" in kwargs["include"]))
        raw = {
            "ids": [f"d{i}" for i in range(lo, hi)],
            "documents": [f"text{i}" for i in range(lo, hi)],
            "metadatas": [{"n": i} for i in range(lo, hi)],
        }
        if "embeddings" in kwargs["include"]:
            raw["embeddings"] = [[float(i)] for i in range(lo, hi)]
        return raw


class _Dst:
    def __init__(self, events):
        self.events = events
        self.upserts = []

    async def upsert(self, **kwargs):
        self.upserts.append(kwargs)
        self.events.append(("upsert", len(kwargs["ids"]), len(kwargs.get("embeddings", []))))


def _patched_kb(src, dst=None):
    kb = AsyncMock()
    kb._async_chroma_client = AsyncMock()
    kb._async_chroma_client.get_collection_or_none = AsyncMock(return_value=src)
    kb._async_chroma_client.get_or_create_collection = AsyncMock(return_value=dst)
    fake = MagicMock()
    fake.get_knowledge_base = AsyncMock(return_value=kb)
    return patch.dict(sys.modules, {"knowledge": fake})


def _summarizer():
    return SprintKbSummarizer.__new__(SprintKbSummarizer)


@pytest.fixture(autouse=True)
def small_pages(monkeypatch):
    monkeypatch.setattr(module, "EMBEDDING_PAGE_SIZE", PAGE)


@pytest.mark.asyncio
async def test_fetch_documents_reads_in_pages_and_holds_no_vectors():
    col = _Col()
    with _patched_kb(col):
        docs = await _summarizer()._fetch_documents(SRC)
    assert [d["id"] for d in docs] == [f"d{i}" for i in range(TOTAL)]
    assert docs[3] == {"id": "d3", "document": "text3", "metadata": {"n": 3}, "embedding": None}
    assert [c["offset"] for c in col.calls] == [0, 2, 4]
    assert all(c["include"] == ["documents", "metadatas"] for c in col.calls), "vectors are never fetched here"


@pytest.mark.asyncio
async def test_direct_merge_streams_each_page_of_vectors_before_reading_the_next():
    events = []
    src, dst = _Col(events), _Dst(events)
    with _patched_kb(src, dst):
        await _summarizer()._direct_merge([{"id": "x"}] * TOTAL, "project:p", uuid.uuid4(), uuid.uuid4(), SRC)
    assert events == [
        ("read", 0, True),
        ("upsert", 2, 2),
        ("read", 2, True),
        ("upsert", 2, 2),
        ("read", 4, True),
        ("upsert", 1, 1),
    ], "one page of vectors is read, written, and dropped before the next is read"
    assert max(len(u["embeddings"]) for u in dst.upserts) <= PAGE
    assert [i for u in dst.upserts for i in u["ids"]] == [f"d{i}" for i in range(TOTAL)]


@pytest.mark.asyncio
async def test_direct_merge_without_a_source_upserts_the_rows_it_was_given():
    dst = _Dst([])
    docs = [{"id": "a", "document": "t", "metadata": {}, "embedding": None}]
    with _patched_kb(None, dst):
        await _summarizer()._direct_merge(docs, "project:p", uuid.uuid4(), uuid.uuid4())
    assert dst.upserts == [{"ids": ["a"], "documents": ["t"], "metadatas": [{}]}]


@pytest.mark.asyncio
async def test_direct_merge_of_a_vanished_source_raises_and_writes_nothing():
    dst = _Dst([])
    with _patched_kb(None, dst):
        with pytest.raises(RuntimeError, match="vanished"):
            await _summarizer()._direct_merge([{"id": "x"}], "project:p", uuid.uuid4(), uuid.uuid4(), SRC)
    assert dst.upserts == []


@pytest.mark.asyncio
async def test_a_small_sprint_is_direct_merged_from_its_source_collection():
    summarizer = _summarizer()
    docs = [{"id": "a", "document": "t", "metadata": {}, "embedding": None}]
    with patch.object(summarizer, "_direct_merge", new=AsyncMock()) as merge:
        sid, pid = uuid.uuid4(), uuid.uuid4()
        text = await summarizer._merge_into_project(docs, "project:p", sid, pid, None, src_collection=SRC)
    assert text == "[direct-merged: 1 docs]"
    merge.assert_awaited_once_with(docs, "project:p", sid, pid, SRC)
