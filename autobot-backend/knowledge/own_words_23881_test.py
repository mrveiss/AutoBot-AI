# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The text of a source is stored, and found, in its own words (#23881).

The real ``store_fact`` and chunked ingest run over in-memory rows. Every write has a similar fact beside it.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

import knowledge.document_ingest as ingest_module
from autobot_shared.fake_credentials import openai_api_key
from autobot_shared.status_enums import OperationOutcome
from knowledge.bulk import BulkOperationsMixin
from knowledge.connectors.models import ConnectorConfig, ContentResult
from knowledge.connectors.web_crawler import WebCrawlerConnector
from knowledge.documents import DocumentsMixin
from knowledge.fact_delete import FACT_NOT_FOUND
from knowledge.fact_store import content_hash
from knowledge.write_buffer import VectorWriteBuffer
from tests.helpers._storing_kb import StoringFakeKB
from transcriber.knowledge.kb_push import _store_documents

A, B, C, X = "The relay restarts at three.", "Lunch is at noon.", "The door is blue.", "Rain is expected."


class _Vectors:
    """The two deletes of a ChromaDB store, over the texts search would find."""

    def __init__(self):
        self.texts: dict = {}
        self._collection = SimpleNamespace(delete=lambda ids: [self.texts.pop(i, None) for i in ids])

    def delete(self, fact_id):
        self.texts.pop(fact_id, None)


class _KB(StoringFakeKB, DocumentsMixin, BulkOperationsMixin):
    def __init__(self):
        super().__init__(vector_store=_Vectors())

    async def _vectorize_fact_in_chromadb(self, fact_id, content, _metadata, *_args, **_kwargs):
        self.vector_store.texts.setdefault(fact_id, content)  # as ChromaDB's add: an id it has stays as it is

    async def _find_duplicate(self, *_args, **_kwargs):
        return {"fact_id": next(iter(self.rows))} if self.rows else None  # something similar is always there

    async def delete_fact(self, fact_id, **_kwargs):
        if (row := self.rows.pop(fact_id, None)) is None:
            return {"status": "error", "message": FACT_NOT_FOUND}
        self.vector_store.delete(fact_id)
        self.redis_client.delete("fact:%s" % fact_id)
        self.redis_client.delete("content_hash:%s" % content_hash(row["content"]))
        return {"status": "success"}

    @property
    def found(self) -> list[str]:
        """What search can find, which has to be what is stored."""
        assert self.vector_store.texts == {fact_id: row["content"] for fact_id, row in self.rows.items()}
        return sorted(self.vector_store.texts.values())


@pytest.fixture
def kb():
    with (
        patch.object(ingest_module, "chunk_plain_text", lambda text, _tokens: text.split("\n\n")),
        _KB().rows_patched() as ready,
    ):
        yield ready


async def _push(kb, *chunks: str, doc_id: str = "doc") -> dict:
    return await kb.add_document("\n\n".join(chunks), {}, doc_id=doc_id)


@pytest.mark.asyncio
async def test_a_passage_similar_to_another_document_is_stored_in_its_own_words(kb) -> None:
    await _push(kb, A, B, doc_id="other")
    result = await _push(kb, "The relay restarts at four.", "Lunch is at one.")
    assert (result["status"], result["duplicate_chunks"]) == ("success", [])
    assert kb.found == sorted([A, B, "The relay restarts at four.", "Lunch is at one."])


@pytest.mark.asyncio
async def test_a_corrected_chunk_replaces_the_old_text_which_can_then_be_stored_again(kb) -> None:
    await _push(kb, A, B, C)
    result = await _push(kb, A, "Lunch is at one.", C)
    assert result["status"] == "success"
    assert kb.found == sorted([A, "Lunch is at one.", C])

    assert (await kb.store_fact(B, {}, "later"))["status"] == "success"


@pytest.mark.asyncio
async def test_a_corrected_document_of_one_chunk_replaces_the_old_text(kb) -> None:
    await _push(kb, A)
    assert (await _push(kb, B))["status"] == "success"
    assert kb.found == [B]


@pytest.mark.asyncio
@pytest.mark.parametrize("before", [(A,), (C, A)], ids=["one-chunk", "several"])
async def test_a_text_corrected_to_one_already_stored_leaves_no_old_words_in_search(kb, before) -> None:
    await kb.store_fact(B, {}, "other")
    await _push(kb, *before)
    await _push(kb, *before[:-1], B)
    assert kb.found == sorted([B, *before[:-1]])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "after",
    [(B, C), (X, A, B, C), (C, B, A), (A, A), (B, A, B)],
    ids=["first-gone", "one-more", "turned", "twice", "mixed"],
)
async def test_passages_that_move_keep_all_their_words(kb, after) -> None:
    await _push(kb, A, B, C)
    result = await _push(kb, *after)
    assert result["status"] == "success"
    assert kb.found == sorted(set(after))
    assert [kb.rows[fact_id]["content"] for fact_id in result["fact_ids"]] == list(after)


@pytest.mark.asyncio
async def test_a_moved_passage_that_held_a_credential_is_not_lost(kb) -> None:
    """The duplicate check is keyed by the text as sent, and only the masked text is kept."""
    said = f"The key is {openai_api_key()} for now."
    await _push(kb, said, B)
    result = await _push(kb, B, said)
    assert (result["status"], result["duplicate_chunks"]) == ("success", [])
    assert len(kb.found) == 2 and B in kb.found


@pytest.mark.asyncio
async def test_a_dropped_text_that_waits_for_the_next_flush_is_not_written_after_all(kb) -> None:
    kb._write_buffer = VectorWriteBuffer(flush_fn=AsyncMock())
    await kb._write_buffer.write("doc", [0.1], A)
    await kb._delete_fact_from_vector_store("doc")
    assert kb._write_buffer.pending_count == 0


@pytest.mark.asyncio
async def test_an_unchanged_document_is_not_stored_twice(kb) -> None:
    first = await _push(kb, A, B)
    kb.redis_client.delete(ingest_module._record_key("doc"))  # the record has a lifetime; the chunks do not
    again = await _push(kb, A, B)
    assert again["fact_ids"] == first["fact_ids"]
    assert again["duplicate_chunks"] == [(0, first["fact_ids"][0]), (1, first["fact_ids"][1])]
    assert kb.found == sorted([A, B])


@pytest.mark.asyncio
async def test_an_interrupted_chunk_with_the_earlier_versions_words_gets_the_new_ones(kb) -> None:
    await _push(kb, A, B)
    digest = ingest_module.content_digest("\n\n".join([A, C]))
    extra = ingest_module._extra(digest, "doc", ["doc"])
    await ingest_module._write_record(kb, "doc", OperationOutcome.PARTIAL, 1, 2, extra)

    assert (await _push(kb, A, C))["status"] == "success"
    assert kb.found == sorted([A, C])


@pytest.mark.asyncio
async def test_a_source_that_now_holds_another_sources_text_is_not_found_by_its_old_one(kb) -> None:
    config = ConnectorConfig(connector_id="c1", connector_type="web_crawler", name="t", config={})
    connector = WebCrawlerConnector(config)

    async def sync(source_id: str, text: str) -> str | None:
        return await connector._ingest_content(ContentResult(source_id, text, "text/plain"))

    with patch("knowledge.get_knowledge_base", AsyncMock(return_value=kb)):
        assert [await sync("one", A), await sync("two", B)] == ["success", "success"]
        assert await sync("one", C) == "success"
        assert kb.found == sorted([B, C])
        assert await sync("one", B) == "duplicate"
    assert kb.found == [B]


@pytest.mark.asyncio
async def test_two_similar_segments_of_a_recording_are_both_stored(kb) -> None:
    said = ["[Ann, 00:01] Agreed.", "[Ann, 00:09] Agreed."]
    fact_ids, tally = await _store_documents(kb, [{"content": text, "metadata": {}} for text in said])
    assert tally == {"indexed": 2, "duplicate": 0, "failed": 0} and len(set(fact_ids)) == 2
    assert kb.found == sorted(said)


@pytest.mark.asyncio
async def test_a_fact_similar_to_another_is_restored_from_a_backup(kb) -> None:
    await kb.store_fact(A, {}, "kept")
    restored = await kb._store_restored_fact({}, "The relay restarts at four.", {}, "gone", False)
    assert restored == {"action": "restored", "embedding": False}
    assert kb.found == sorted([A, "The relay restarts at four."])


@pytest.mark.asyncio
async def test_a_caller_that_asks_for_it_still_gets_the_similar_fact(kb) -> None:
    await kb.store_fact(A, {}, "kept")
    again = await kb.store_fact("The relay restarts at four.", {}, near_match=True)
    assert (again["status"], again["fact_id"], kb.found) == ("duplicate", "kept", [A])
