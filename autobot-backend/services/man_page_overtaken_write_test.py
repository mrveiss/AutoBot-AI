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
import functools
import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from background_vectorization import PENDING_SET_KEY
from knowledge import document_ingest
from knowledge.documents import DocumentsMixin
from models.knowledge_fact import KnowledgeFact
from services import man_page_ingestion, man_page_store
from services.man_page_store import PageWrite
from testkit.fake_async_session import FakeAsyncSession
from testkit.fake_claim_store import fact_claim_store  # noqa: F401 -- autouse
from tests.helpers._storing_kb import StoringFakeKB

_PAGE = {"unique_key": "host:os:printf:1", "visibility": "system", "category": "system/manpages"}
_NOTE = "my own note"


class _PageKb(StoringFakeKB, DocumentsMixin):
    """The real store, update, document ingest and checked delete; only the embedding is made up."""

    def __init__(self, rows):
        super().__init__(vector_store=object())
        self.table = rows
        self.vectors: dict = {}
        self.embedding = "works"  # or "fails", "breaks", "is cancelled"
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
        if self.embedding == "breaks":
            raise ConnectionError("the vector store is gone")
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
    monkeypatch.setattr("knowledge.fact_entries.index_ownership", AsyncMock())
    monkeypatch.setattr(document_ingest, "chunk_plain_text", lambda text, _tokens: text.split("|"))
    return _PageKb(session.rows)


async def _in_another_request(work):
    """Nothing of the scan's own context, its claim included, reaches *work*."""
    return await asyncio.get_running_loop().create_task(work, context=contextvars.Context())


def _edit(kb, fact_id, claimed=True, **change):
    """A person's edit. ``claimed=False``: one that the claim of the write in progress did not keep out."""
    change = change or {"content": _NOTE}

    async def edit():
        write = kb.update_fact if claimed else functools.partial(_PageKb.update_fact.__wrapped__, kb)
        assert (await _in_another_request(write(fact_id, **change)))["status"] == "success"

    return edit


async def _page(kb, text):
    return await man_page_store.store_page_text(kb, text, dict(_PAGE))


async def _document(kb, text):
    return await man_page_store.store_page_document(kb, text, {"category": "system/manpages"}, "man-printf")


def _only_fact(kb) -> str:
    ((_model, fact_id),) = kb.table
    return fact_id


def _pending(kb, fact_id) -> bool:
    return kb.row(fact_id).metadata_json[man_page_store.TEXT_PENDING]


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

    assert await _page(kb, "second edition") is PageWrite.OVERTAKEN
    assert kb.says(fact_id) == (_NOTE, _NOTE) and kb.vectors == {fact_id: _NOTE}
    assert await _page(kb, "second edition") is PageWrite.HELD  # and then kept
    assert kb.says(fact_id) == (_NOTE, _NOTE)


@pytest.mark.parametrize("moment", ["after_row_write", "while_embedding"])
@pytest.mark.asyncio
async def test_an_edit_sent_while_the_page_is_written_is_told_to_retry_and_then_kept(kb, moment):
    await _page(kb, "first edition")
    fact_id = _only_fact(kb)
    answers = []

    async def edit():
        answers.append(await _in_another_request(kb.update_fact(fact_id, content=_NOTE)))

    setattr(kb, moment, edit)

    assert await _page(kb, "second edition") is PageWrite.STORED
    assert [answer.get("busy") for answer in answers] == [True]
    assert kb.says(fact_id) == ("second edition", "second edition")

    await edit()

    assert answers[1]["status"] == "success"
    assert await _page(kb, "third edition") is PageWrite.HELD
    assert kb.says(fact_id) == (_NOTE, _NOTE)


@pytest.mark.parametrize("moment", ["after_row_write", "while_embedding"])
@pytest.mark.asyncio
async def test_an_edit_made_while_the_page_is_written_has_the_last_word(kb, moment):
    await _page(kb, "first edition")
    fact_id = _only_fact(kb)
    setattr(kb, moment, _edit(kb, fact_id, claimed=False))

    assert await _page(kb, "second edition") is PageWrite.OVERTAKEN
    assert kb.says(fact_id) == (_NOTE, _NOTE)
    assert fact_id not in kb.vectors, "search would find the page's words for the person's fact"
    assert fact_id in kb.redis_client.sets[PENDING_SET_KEY]


@pytest.mark.asyncio
async def test_an_edited_title_is_not_lost_to_a_page_judged_before_it(kb):
    await _page(kb, "first edition")
    fact_id = _only_fact(kb)
    kb.after_row_write = _edit(kb, fact_id, claimed=False, metadata={"title": "renamed"})

    await _page(kb, "second edition")

    assert kb.row(fact_id).metadata_json["title"] == "renamed"


@pytest.mark.parametrize("edition,outcome", [("second edition", PageWrite.STORED), ("first edition", PageWrite.HELD)])
@pytest.mark.asyncio
async def test_what_only_the_row_holds_outlives_a_write_of_the_page(kb, monkeypatch, edition, outcome):
    """The copy is older than the row and no date says so; ``first edition`` only records the marks."""
    reindexed = AsyncMock()
    monkeypatch.setattr("knowledge.facts.reindex_ownership", reindexed)
    await _page(kb, "first edition")
    fact_id = _only_fact(kb)
    marks = (man_page_store.TEXT_DIGEST, man_page_store.TEXT_PENDING)
    older = {key: value for key, value in kb.row(fact_id).metadata_json.items() if key not in marks}
    kb.redis_client.hset(f"fact:{fact_id}", {"metadata": json.dumps({**older, "tags": ["mine"]})})
    kb.row(fact_id).metadata_json = {**older, "visibility": "private", "node_id": "n1"}

    assert await _page(kb, edition) is outcome

    held = kb.row(fact_id).metadata_json
    assert (held["visibility"], held["node_id"], held["tags"]) == ("private", "n1", ["mine"])
    assert json.loads(kb.redis_client.hgetall(f"fact:{fact_id}")["metadata"]) == held
    reindexed.assert_awaited_once()  # the fact was still filed under the older visibility


@pytest.mark.parametrize("new", ["one|second edition", "one"], ids=["chunk-rewritten", "chunk-dropped"])
@pytest.mark.asyncio
async def test_a_chunk_edited_after_the_document_was_judged_stays(kb, new):
    assert (await _document(kb, "one|two"))["status"] == "success"
    chunk = man_page_store.chunk_fact_id("man-printf", 1)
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
        assert await _page(kb, "first edition") is PageWrite.UNFINISHED
    except asyncio.CancelledError:
        assert embedding == "is cancelled"
    fact_id = _only_fact(kb)
    assert _pending(kb, fact_id) is True and kb.vectors == {}
    kb.embedding = "works"

    assert await _page(kb, "first edition") is PageWrite.STORED
    assert _pending(kb, fact_id) is False and kb.vectors == {fact_id: "first edition"}
    assert await _page(kb, "first edition") is PageWrite.HELD


@pytest.mark.asyncio
async def test_an_update_without_its_vector_keeps_the_pending_mark(kb):
    await _page(kb, "first edition")
    fact_id = _only_fact(kb)
    kb.embedding = "fails"

    assert await _page(kb, "second edition") is PageWrite.UNFINISHED
    assert _pending(kb, fact_id) is True
    kb.embedding = "works"

    assert await _page(kb, "second edition") is PageWrite.STORED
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
    chunk = man_page_store.chunk_fact_id("man-printf", 1)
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
    chunk = man_page_store.chunk_fact_id("man-printf", 1)
    kb.redis_client.hset(f"fact:{chunk}", {"content": _NOTE})

    assert (await _document(kb, "one|second edition"))["status"] == "kept"
    assert kb.redis_client.hgetall(f"fact:{chunk}")["content"] == _NOTE


@pytest.mark.parametrize("embedding", ["fails", "breaks"])
@pytest.mark.asyncio
async def test_an_edit_is_served_although_the_pages_own_vectors_fail(kb, embedding):
    """The edit lands between the page's row and its Redis copy, so the copy gets the page's text last."""
    await _page(kb, "first edition")
    fact_id = _only_fact(kb)

    async def edited_then_no_vectors():
        await _edit(kb, fact_id, claimed=False)()
        kb.embedding = embedding

    kb.after_row_write = edited_then_no_vectors

    assert await _page(kb, "second edition") is PageWrite.OVERTAKEN
    assert kb.says(fact_id) == (_NOTE, _NOTE)
    assert fact_id in kb.redis_client.sets[PENDING_SET_KEY]
    assert await _page(kb, "second edition") is PageWrite.HELD  # kept
    assert kb.says(fact_id) == (_NOTE, _NOTE)


@pytest.mark.asyncio
async def test_a_copy_that_could_not_be_written_follows_the_row(kb, monkeypatch):
    await _page(kb, "first edition")
    fact_id = _only_fact(kb)
    hset = kb.redis_client.hset

    def refuses_once(*_args, **_kwargs):
        monkeypatch.setattr(kb.redis_client, "hset", hset)
        raise ConnectionError("no copy")

    monkeypatch.setattr(kb.redis_client, "hset", refuses_once)

    assert await _page(kb, "second edition") is PageWrite.UNFINISHED
    assert kb.says(fact_id) == ("second edition", "second edition")
    assert await _page(kb, "second edition") is PageWrite.STORED


_CTX = dict.fromkeys(("os_version", "os_type", "architecture", "kernel_version"), "x")
_CTX.update(machine_id="host", machine_ip="127.0.0.1", os_name="ubuntu")


@pytest.fixture
def refresh(kb, monkeypatch):
    """A full index of two commands; ``refresh.manual`` is what ``man`` prints for each."""
    manual = {"ls": "NAME ls", "cat": "NAME cat"}

    async def man(command, _section):
        return manual[command]

    monkeypatch.setattr(man_page_ingestion, "_get_man_content", man)
    monkeypatch.setattr(man_page_ingestion, "_get_man_page_description", AsyncMock(return_value="d"))
    monkeypatch.setattr(man_page_ingestion, "host_node_id", AsyncMock(return_value=None))

    async def run():
        return await man_page_ingestion.index_commands_in_batches(kb, [("ls", "1"), ("cat", "1")], _CTX)

    run.manual = manual
    return run


@pytest.mark.parametrize(
    "what,counted", [("no vector", {"indexed": 1, "unfinished": 1}), ("refused", {"storage_failed": 1})]
)
@pytest.mark.asyncio
async def test_a_run_with_one_bad_page_among_held_ones_succeeds_and_says_it(kb, refresh, monkeypatch, what, counted):
    assert await refresh() == man_page_store.BatchOutcome(indexed=2)
    refresh.manual["ls"] = "NAME ls, second edition"
    if what == "refused":
        monkeypatch.setattr(kb, "update_fact", AsyncMock(return_value={"status": "error"}))
    kb.embedding = "fails"
    said = MagicMock()
    monkeypatch.setattr(man_page_ingestion.logger, "warning", said)

    for _again in range(2):  # the page is open at every run, and no run fails for it
        assert await refresh() == man_page_store.BatchOutcome(held=1, **counted)

    assert [call.args[0].startswith("Not every man page is finished") for call in said.call_args_list] == [True, True]


@pytest.mark.asyncio
async def test_a_run_without_an_embedding_model_stores_the_pages_and_leaves_them_pending(kb, refresh):
    kb.embedding = "fails"

    assert await refresh() == man_page_store.BatchOutcome(indexed=2, unfinished=2)
    assert all(_pending(kb, fact_id) for _model, fact_id in kb.table)
    kb.embedding = "works"

    assert await refresh() == man_page_store.BatchOutcome(indexed=2)
    assert not any(_pending(kb, fact_id) for _model, fact_id in kb.table) and len(kb.vectors) == 2


@pytest.mark.asyncio
async def test_a_run_whose_every_page_the_store_refuses_fails(kb, refresh, monkeypatch):
    monkeypatch.setattr(kb, "store_fact", AsyncMock(return_value={"status": "error"}))

    with pytest.raises(man_page_ingestion.ManPageIndexingError, match="rejected all 2"):
        await refresh()
