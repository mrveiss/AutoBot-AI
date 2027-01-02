# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A scanned page is written only over the fact that was judged, and is finished only with its vectors (#24106).

The knowledge base's own writes, reads and checked delete run here, over an in-memory row table, Redis and vectors.
"""

from __future__ import annotations

import asyncio
import contextvars
from unittest.mock import AsyncMock

import pytest

from background_vectorization import PENDING_SET_KEY
from knowledge import document_ingest
from knowledge.documents import DocumentsMixin
from models.knowledge_fact import KnowledgeFact
from services import man_page_ingestion as ingest
from testkit.fake_async_session import FakeAsyncSession
from tests.helpers._storing_kb import StoringFakeKB

_PAGE = {"unique_key": "host:os:printf:1", "visibility": "system", "category": "system/manpages"}
_NOTE = "my own note"


class _PageKb(StoringFakeKB, DocumentsMixin):
    """The real store, update, document ingest and checked delete; only the embedding is made up."""

    def __init__(self, rows):
        super().__init__(vector_store=object())
        self.table = rows
        self.vectors: dict = {}
        self.embedding = "works"  # or "fails", "is cancelled"
        self.while_embedding = self.after_row_write = self.before_document = None  # each awaited once
        self.redis().hget.return_value = None  # in no category

    async def _once(self, name):
        hook = getattr(self, name)
        setattr(self, name, None)
        if hook is not None:
            await hook()

    async def _vectorize_fact_in_chromadb(self, fact_id, content, _metadata, *_args, **_kwargs):
        if self.embedding == "is cancelled":
            raise asyncio.CancelledError
        if self.embedding == "fails":
            return False
        await self._once("while_embedding")
        self.vectors[fact_id] = content
        return True

    _revectorize_fact = _vectorize_fact_in_chromadb

    async def _sync_fact_metadata_in_chromadb(self, _fact_id, _metadata):
        return True

    async def _delete_fact_from_vector_store(self, fact_id):
        self.vectors.pop(fact_id, None)

    async def _durable_update_or_adopt(self, *args, **kwargs):
        written = await super()._durable_update_or_adopt(*args, **kwargs)
        await self._once("after_row_write")
        return written

    async def add_document(self, content, metadata=None, doc_id=None):
        await self._once("before_document")
        return await super().add_document(content, metadata, doc_id)

    def row(self, fact_id):
        return self.table[(KnowledgeFact, fact_id)]

    def says(self, fact_id) -> tuple:
        """The text of the row and of its Redis copy."""
        return self.row(fact_id).content, self.redis_client.hgetall(f"fact:{fact_id}")["content"]


@pytest.fixture
def kb(monkeypatch):
    session = FakeAsyncSession()
    monkeypatch.setattr("knowledge.fact_store.get_async_session_factory", lambda: lambda: session)
    monkeypatch.setattr("knowledge.fact_store._note_for_embedding_switch", AsyncMock())
    monkeypatch.setattr("knowledge.facts.index_ownership", AsyncMock())
    monkeypatch.setattr(document_ingest, "chunk_plain_text", lambda text, _tokens: text.split("|"))
    return _PageKb(session.rows)


def _edit(kb, fact_id, **change):
    """A person's edit, made by another request: nothing of the scan's own context reaches it."""
    change = change or {"content": _NOTE}

    async def edit():
        request = asyncio.get_running_loop().create_task(
            kb.update_fact(fact_id, **change), context=contextvars.Context()
        )
        assert (await request)["status"] == "success"

    return edit


async def _page(kb, text):
    return await ingest.store_page_text(kb, text, dict(_PAGE))


async def _document(kb, text):
    return await ingest.store_page_document(kb, text, {"category": "system/manpages"}, "man-printf")


def _only_fact(kb) -> str:
    ((_model, fact_id),) = kb.table
    return fact_id


def _pending(kb, fact_id) -> bool:
    return kb.row(fact_id).metadata_json[ingest.TEXT_PENDING]


@pytest.mark.asyncio
async def test_an_edit_made_after_the_page_was_judged_is_not_overwritten(kb, monkeypatch):
    await _page(kb, "first edition")
    fact_id = _only_fact(kb)
    write = kb.update_fact

    async def overtaken(*args, **kwargs):
        monkeypatch.setattr(kb, "update_fact", write)
        await _edit(kb, fact_id)()
        return await write(*args, **kwargs)

    monkeypatch.setattr(kb, "update_fact", overtaken, raising=False)

    assert await _page(kb, "second edition") is False  # offered again
    assert kb.says(fact_id) == (_NOTE, _NOTE) and kb.vectors == {fact_id: _NOTE}
    assert await _page(kb, "second edition") is None  # and then kept
    assert kb.says(fact_id) == (_NOTE, _NOTE)


@pytest.mark.parametrize("moment", ["after_row_write", "while_embedding"])
@pytest.mark.asyncio
async def test_an_edit_made_while_the_page_is_written_has_the_last_word(kb, moment):
    await _page(kb, "first edition")
    fact_id = _only_fact(kb)
    setattr(kb, moment, _edit(kb, fact_id))

    assert await _page(kb, "second edition") is False
    assert kb.says(fact_id) == (_NOTE, _NOTE)
    assert fact_id not in kb.vectors, "search would find the page's words for the person's fact"
    assert fact_id in kb.redis_client.sets[PENDING_SET_KEY]


@pytest.mark.asyncio
async def test_an_edited_title_is_not_lost_to_a_page_judged_before_it(kb):
    await _page(kb, "first edition")
    fact_id = _only_fact(kb)
    kb.after_row_write = _edit(kb, fact_id, metadata={"title": "renamed"})

    await _page(kb, "second edition")

    assert kb.row(fact_id).metadata_json["title"] == "renamed"


@pytest.mark.parametrize("new", ["one|second edition", "one"], ids=["chunk-rewritten", "chunk-dropped"])
@pytest.mark.asyncio
async def test_a_chunk_edited_after_the_document_was_judged_stays(kb, new):
    assert (await _document(kb, "one|two"))["status"] == "success"
    chunk = ingest.chunk_fact_id("man-printf", 1)
    kb.before_document = _edit(kb, chunk)

    assert (await _document(kb, new))["status"] not in ("success", "duplicate", "kept")  # offered again
    assert kb.says(chunk) == (_NOTE, _NOTE)
    assert (await _document(kb, new))["status"] == "kept"
    assert kb.says(chunk) == (_NOTE, _NOTE)


@pytest.mark.parametrize("embedding", ["fails", "is cancelled"])
@pytest.mark.asyncio
async def test_a_first_store_without_its_vector_is_finished_by_the_next_scan(kb, embedding):
    kb.embedding = embedding
    try:
        assert await _page(kb, "first edition") is False
    except asyncio.CancelledError:
        assert embedding == "is cancelled"
    fact_id = _only_fact(kb)
    assert _pending(kb, fact_id) is True and kb.vectors == {}
    kb.embedding = "works"

    assert await _page(kb, "first edition") is True
    assert _pending(kb, fact_id) is False and kb.vectors == {fact_id: "first edition"}
    assert await _page(kb, "first edition") is None


@pytest.mark.asyncio
async def test_an_update_without_its_vector_keeps_the_pending_mark(kb):
    await _page(kb, "first edition")
    fact_id = _only_fact(kb)
    kb.embedding = "fails"

    assert await _page(kb, "second edition") is False
    assert _pending(kb, fact_id) is True
    kb.embedding = "works"

    assert await _page(kb, "second edition") is True
    assert _pending(kb, fact_id) is False and kb.vectors[fact_id] == "second edition"


@pytest.mark.parametrize("text", ["one", "one|two"], ids=["one-chunk", "several"])
@pytest.mark.parametrize("embedding", ["fails", "is cancelled"])
@pytest.mark.asyncio
async def test_a_document_without_its_vectors_is_finished_by_the_next_scan(kb, embedding, text):
    kb.embedding = embedding
    try:
        assert (await _document(kb, text))["status"] == "error"
    except asyncio.CancelledError:
        assert embedding == "is cancelled"
    kb.embedding = "works"

    assert (await _document(kb, text))["status"] in ("success", "duplicate")
    assert sorted(kb.vectors.values()) == text.split("|")
    assert not any(_pending(kb, fact_id) for _model, fact_id in kb.table)


@pytest.mark.parametrize("with_row", [True, False], ids=["row", "redis-copy-only"])
@pytest.mark.parametrize("new", ["one|second edition", "one"], ids=["chunk-rewritten", "chunk-dropped"])
@pytest.mark.asyncio
async def test_a_chunk_whose_metadata_cannot_be_read_is_kept(kb, new, with_row):
    await _document(kb, "one|two")
    chunk = ingest.chunk_fact_id("man-printf", 1)
    await _edit(kb, chunk)()
    kb.redis_client.hset(f"fact:{chunk}", {"metadata": "{broken"})
    if not with_row:
        del kb.table[(KnowledgeFact, chunk)]

    assert (await _document(kb, new))["status"] == "kept"
    assert kb.redis_client.hgetall(f"fact:{chunk}")["content"] == _NOTE


@pytest.mark.asyncio
async def test_a_text_that_only_the_redis_copy_holds_is_kept(kb):
    """Going back to an earlier version of a fact writes the copy and not the row."""
    await _document(kb, "one|two")
    chunk = ingest.chunk_fact_id("man-printf", 1)
    kb.redis_client.hset(f"fact:{chunk}", {"content": _NOTE})

    assert (await _document(kb, "one|second edition"))["status"] == "kept"
    assert kb.redis_client.hgetall(f"fact:{chunk}")["content"] == _NOTE
