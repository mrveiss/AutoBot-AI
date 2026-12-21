# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""_fetch_all_chunks reads the knowledge base's real collection handle (#16707).

No production code ever defined `chroma_collection` on the knowledge base;
`_fetch_all_chunks` read it anyway, so `/knowledge-maintenance/lint` raised
AttributeError the moment it tried to load chunks. The double here exposes
only `vector_store._collection` -- the real attribute knowledge/search.py's
own ChromaDB access uses -- and nothing named `chroma_collection`, so a
regression back to the old attribute fails loudly instead of silently
passing because a Mock auto-vivifies whatever is asked of it.
"""

import pytest

from api import knowledge_lint_chunks
from api.knowledge_maintenance import _fetch_all_chunks
from tests.fixtures.paged_collection import PagedCollection


class _FakeChromaCollection(PagedCollection):
    """A plain object, not a Mock -- accessing an attribute that doesn't exist here raises AttributeError
    instead of returning another Mock.  It holds the paged ``get`` contract: limit/offset asserted on every
    read, rows sliced by them (#23426)."""

    def __init__(self, documents, metadatas):
        metas = metadatas or [{} for _ in documents]
        super().__init__([(f"c{i}", m, d) for i, (d, m) in enumerate(zip(documents, metas))])


class _FakeVectorStore:
    def __init__(self, collection: _FakeChromaCollection):
        self._collection = collection


class _FakeKnowledgeBase:
    """Exposes only the attributes a real KnowledgeBase has -- no
    `chroma_collection`, so the pre-fix code would AttributeError here too."""

    def __init__(self, collection: _FakeChromaCollection):
        self.vector_store = _FakeVectorStore(collection)


@pytest.mark.asyncio
async def test_fetch_all_chunks_reads_the_real_collection_handle():
    collection = _FakeChromaCollection(
        documents=["first chunk", "second chunk"],
        metadatas=[{"source": "a"}, {"source": "b"}],
    )
    kb = _FakeKnowledgeBase(collection)

    chunks = await _fetch_all_chunks(kb)

    assert chunks == [
        {"text": "first chunk", "metadata": {"source": "a"}},
        {"text": "second chunk", "metadata": {"source": "b"}},
    ]


@pytest.mark.asyncio
async def test_fetch_all_chunks_defaults_missing_metadata_to_empty_dicts():
    collection = _FakeChromaCollection(documents=["only chunk"], metadatas=None)
    kb = _FakeKnowledgeBase(collection)

    chunks = await _fetch_all_chunks(kb)

    assert chunks == [{"text": "only chunk", "metadata": {}}]


def test_the_double_has_no_chroma_collection_attribute():
    """Control: proves the double would have caught the original bug."""
    kb = _FakeKnowledgeBase(_FakeChromaCollection([], []))
    assert not hasattr(kb, "chroma_collection")


@pytest.mark.asyncio
@pytest.mark.parametrize("total", [5, 4, 0])
async def test_fetch_all_chunks_reads_every_page(monkeypatch, total):
    """5 chunks end on a short page, 4 on an exact multiple of the page (trailing empty read), 0 on none."""
    monkeypatch.setattr(knowledge_lint_chunks, "METADATA_PAGE_SIZE", 2)
    collection = _FakeChromaCollection([f"chunk {i}" for i in range(total)], [{"n": i} for i in range(total)])

    chunks = await _fetch_all_chunks(_FakeKnowledgeBase(collection))

    assert [c["text"] for c in chunks] == [f"chunk {i}" for i in range(total)]
    assert collection.offsets() == [2 * k for k in range(total // 2 + 1)]
