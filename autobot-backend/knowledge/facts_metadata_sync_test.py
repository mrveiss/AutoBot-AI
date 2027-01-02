# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Regression tests for Issue #12623 — ``update_fact`` metadata-only updates must
sync ChromaDB, not just Redis.

Before this fix, ``update_fact(fact_id, metadata=...)`` (no ``content``
argument) only re-synced the vector store when *content* also changed
(``_revectorize_fact``). A pure metadata change — e.g. the #12623 promotion
gate flipping ``collection`` from ``research`` to the general value — was
written to Redis but silently never reached ChromaDB, so any
ChromaDB-filtered search (like the #12622 chat-RAG quarantine filter) would
still see the stale metadata and the fact would remain invisible even after
"promotion".
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from knowledge import facts as facts_module
from knowledge.fact_delete import delete_fact_vector
from knowledge.facts import FactsMixin
from knowledge.ownership import AccessLevel, VisibilityLevel
from knowledge.reindex_source import context_group
from knowledge.vector_metadata_sync import SEARCH_FILTER_KEYS, stale_access
from testkit.fake_claim_store import fact_claim_store  # noqa: F401 -- autouse


@pytest.fixture(autouse=True)
def _durable_row_exists():
    """Stand in for the ``knowledge_facts`` row every update now writes (#15663).

    ``update_fact`` writes the durable row before the projections, and that write
    is deliberately allowed to fail the call — an update that reached only Redis
    is an update the next restart can undo. These tests are about the ChromaDB
    metadata sync and construct no database, so without this the durable write
    raises and every assertion below sees ``status == "error"``.
    """
    with patch("knowledge.fact_store.update_fact", new=AsyncMock(return_value=True)):
        yield


class _KB(FactsMixin):
    """Minimal FactsMixin host with the collaborators update_fact touches."""

    def __init__(self, existing_metadata: dict):
        self.ensure_initialized = MagicMock()
        self.redis_client = MagicMock()
        self.redis_client.exists.return_value = True
        self.redis_client.hgetall.return_value = {
            b"content": b"unchanged content",
            b"metadata": json.dumps(existing_metadata).encode("utf-8"),
            b"timestamp": b"2026-01-01T00:00:00+00:00",
        }
        self.vector_store = MagicMock()
        self.vector_store._collection = MagicMock()
        self._async_redis = AsyncMock()
        self._async_redis.hget.return_value = None  # uncategorised: no quarantine index to sync

    def redis(self):
        return self._async_redis


@pytest.mark.asyncio
async def test_metadata_only_update_syncs_chromadb():
    """A metadata-only update() call must push the change to ChromaDB too."""
    kb = _KB({"collection": "research", "fact_id": "fact-1"})

    result = await kb.update_fact("fact-1", metadata={"collection": "general"})

    assert result["status"] == "success"
    kb.vector_store._collection.update.assert_called_once()
    call_kwargs = kb.vector_store._collection.update.call_args.kwargs
    assert call_kwargs["ids"] == ["fact-1"]
    assert call_kwargs["metadatas"][0]["collection"] == "general"


@pytest.mark.asyncio
async def test_content_update_still_uses_revectorize_not_metadata_sync():
    """A content change re-embeds via _revectorize_fact — the metadata-only
    path must NOT also fire (would be a redundant/duplicate vector-store write)."""
    kb = _KB({"collection": "research", "fact_id": "fact-1"})
    kb._revectorize_fact = AsyncMock()
    kb._sync_fact_metadata_in_chromadb = AsyncMock()

    await kb.update_fact("fact-1", content="new content", metadata={"collection": "general"})

    kb._revectorize_fact.assert_awaited_once()
    kb._sync_fact_metadata_in_chromadb.assert_not_awaited()


@pytest.mark.asyncio
async def test_no_vector_store_skips_sync_without_error():
    """A KB with no vector store configured must not raise on metadata update."""
    kb = _KB({"collection": "research"})
    kb.vector_store = None

    result = await kb.update_fact("fact-1", metadata={"collection": "general"})

    assert result["status"] == "success"


@pytest.mark.asyncio
async def test_chromadb_sync_failure_does_not_fail_the_update():
    """A ChromaDB error during the sync of a field no search filters on is not an update failure."""
    kb = _KB({"collection": "research"})
    kb.vector_store._collection.update.side_effect = RuntimeError("chroma unreachable")

    result = await kb.update_fact("fact-1", metadata={"title": "renamed"})

    assert result["status"] == "success"


@pytest.mark.asyncio
async def test_a_failed_access_change_is_reported_to_the_caller_each_time_it_is_sent():
    """#16654: search decides access from the vector row, so the caller must not be told the change applies."""
    kb = _KB({"visibility": "system"})
    kb.vector_store._collection.update.side_effect = RuntimeError("chroma unreachable")

    first = await kb.update_fact("fact-1", metadata={"visibility": "private"})
    resent = await kb.update_fact("fact-1", metadata={"visibility": "private"})

    assert [first["status"], resent["status"]] == ["error", "error"]

    kb.vector_store._collection.update.side_effect = None
    assert (await kb.update_fact("fact-1", metadata={"visibility": "private"}))["status"] == "success"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "key", ["visibility", "collection", "verification_status", "superseded_pending", "valid_until", "owner_id"]
)
async def test_a_failed_write_of_any_field_search_filters_on_is_reported(key):
    assert key in SEARCH_FILTER_KEYS
    assert stale_access(False, "f", {key: "x"})["search_stale"] is True
    assert stale_access(True, "f", {key: "x"}) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("proven", [[], ["fact-1"]], ids=["alone", "beside the fact's own row"])
async def test_rows_that_only_name_the_fact_as_a_document_count_as_not_written(proven):
    kb = _KB({"visibility": "system"})
    named = {"ids": ["uuid-1"], "metadatas": [{"document_id": "fact-1"}]}
    own = {"ids": proven, "metadatas": [{"fact_id": "fact-1"} for _ in proven]}
    kb.vector_store._collection.get.side_effect = lambda ids=None, where=None, **_: (
        named if where and "$or" in where else own
    )

    result = await kb.update_fact("fact-1", metadata={"visibility": "private"})

    assert result["status"] == "error" and result["search_stale"]
    assert "save the text of the fact again" in result["message"]
    assert kb.vector_store._collection.update.call_args.kwargs["ids"] == ["fact-1"]


@pytest.mark.asyncio
async def test_an_access_change_with_new_content_is_reported_when_the_old_row_stays():
    kb = _KB({"visibility": "system"})
    kb._revectorize_fact = AsyncMock(side_effect=RuntimeError("delete refused"))

    access = await kb.update_fact("fact-1", content="new", metadata={"visibility": "private"})
    plain = await kb.update_fact("fact-1", content="newer", metadata={"title": "t"})

    assert access["search_stale"] is True
    assert plain == {"status": "error", "message": "Knowledge operation failed"}


@pytest.mark.parametrize("vectors", ["written", "not written", "no store"])
@pytest.mark.asyncio
async def test_a_new_text_without_its_vector_is_a_success_that_says_search_is_behind(vectors):
    kb = _KB({"title": "t"})
    kb._revectorize_fact = AsyncMock(return_value=vectors == "written")
    if vectors == "no store":
        kb.vector_store = None

    result = await kb.update_fact("fact-1", content="new")

    behind = {} if vectors == "written" else {"search_stale": True}
    assert bool(result.pop("message", "")) is (vectors != "written")  # a share answers with it
    assert result == {"status": "success", "fact_id": "fact-1", "action": "updated", **behind}


def _vector_row(kb: _KB, context_for: dict | None) -> None:
    """The fact's row; *context_for* is the metadata a reindex wrote its context for, ``None`` for no context."""
    row = {} if context_for is None else {"has_context": True, "context_group": context_group(context_for)}
    found = {"ids": ["fact-1"], "metadatas": [row]}
    empty = {"ids": [], "metadatas": []}
    kb.vector_store._collection.get.side_effect = lambda ids=None, **_: found if ids else empty


_CHUNK = {"visibility": "system", "document_id": "doc-1"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [{"visibility": "private"}, {"document_id": "doc-2"}, {"shared_with": ["u2"]}],
    ids=lambda c: next(iter(c)),
)
async def test_a_chunk_with_context_that_leaves_its_group_is_embedded_again_from_its_own_text(change):
    """#23802: the context in its embedding was written for the document and the readers it had before."""
    kb = _KB(_CHUNK)
    _vector_row(kb, _CHUNK)
    kb._revectorize_fact = AsyncMock()

    assert (await kb.update_fact("fact-1", metadata=change))["status"] == "success"

    kb._revectorize_fact.assert_awaited_once()
    assert kb._revectorize_fact.await_args.args[1] == "unchanged content"
    assert change.items() <= kb._revectorize_fact.await_args.args[2].items()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "context_for, change",
    [(None, {"visibility": "private"}), (None, {"document_id": "doc-2"}), (_CHUNK, {"title": "renamed"})],
    ids=["no context, other readers", "no context, other document", "context, same group"],
)
async def test_an_update_that_outdates_no_context_only_syncs_the_metadata(context_for, change):
    kb = _KB(_CHUNK)
    _vector_row(kb, context_for)
    kb._revectorize_fact = AsyncMock()

    assert (await kb.update_fact("fact-1", metadata=change))["status"] == "success"

    kb._revectorize_fact.assert_not_awaited()
    kb.vector_store._collection.update.assert_called_once()


class _Rows:
    """The vector store and its collection, over ``{row id: [document, metadata, embedding]}``."""

    def __init__(self, rows: dict):
        self.rows, self._collection = rows, self
        self.update = MagicMock(side_effect=self._update)

    def get(self, ids=None, where=None, limit=None, offset=0, **_):
        clauses = (where or {}).get("$or", [where] if where else [])
        found = [i for i in ids or [] if i in self.rows] or [
            i for i, row in self.rows.items() if any(clause.items() <= row[1].items() for clause in clauses)
        ]
        found = found[offset:][:limit]
        return {
            "ids": found,
            "documents": [self.rows[i][0] for i in found],
            "metadatas": [self.rows[i][1] for i in found],
        }

    def _update(self, ids, metadatas, embeddings=None):
        for row_id, changes, vector in zip(ids, metadatas, embeddings or [None] * len(ids)):
            if row_id in self.rows:
                self.rows[row_id][1] = {**self.rows[row_id][1], **changes}
                self.rows[row_id][2] = self.rows[row_id][2] if vector is None else vector

    def delete(self, ref_doc_id=None, ids=None):
        for row_id in ids or [i for i, row in self.rows.items() if row[1].get("document_id") == ref_doc_id]:
            self.rows.pop(row_id, None)

    def add(self, documents):
        for doc in documents:  # as the real store: an id already there is left alone
            self.rows.setdefault(doc.doc_id, [doc.text, dict(doc.metadata), doc.embedding])


_OLD_VECTOR, _NEW_VECTOR = [0.0, 1.0], [1.0, 0.0]


def _enriched_kb(monkeypatch, embed: AsyncMock) -> _KB:
    """A KB whose one row holds an enriched chunk; only the embedding model is made up."""
    kb = _KB(_CHUNK)
    row = {"fact_id": "fact-1", "has_context": True, "context_group": context_group(_CHUNK), "visibility": "system"}
    kb.vector_store = _Rows({"fact-1": ["unchanged content", row, _OLD_VECTOR]})
    space = SimpleNamespace(model="m", vector_store=kb.vector_store, write_buffer=AsyncMock(stopped=True))
    monkeypatch.setattr(facts_module, "current_space", AsyncMock(return_value=space))
    monkeypatch.setattr(facts_module, "_generate_embedding_with_npu_fallback", embed)
    monkeypatch.setattr("knowledge.fact_store.record_vector_seen", AsyncMock())
    return kb


_FAILURES = pytest.mark.parametrize(
    "failure", [{"return_value": []}, {"side_effect": RuntimeError("backend down")}], ids=["empty", "raises"]
)


@pytest.mark.asyncio
@_FAILURES
@pytest.mark.parametrize("change", [{"visibility": "private"}, {"document_id": "doc-2"}], ids=["readers", "document"])
async def test_a_failed_embedding_keeps_the_old_row_with_the_new_metadata(monkeypatch, failure, change):
    kb = _enriched_kb(monkeypatch, AsyncMock(**failure))

    result = await kb.update_fact("fact-1", metadata=change)

    assert result["status"] == "success" and result["search_stale"] and result["message"]
    document, row, vector = kb.vector_store.rows["fact-1"]
    assert (document, vector, row["context_group"]) == ("unchanged content", _OLD_VECTOR, context_group(_CHUNK))
    assert change.items() <= row.items()
    assert kb.redis_client.sadd.call_args.args[1] == "fact-1"


@pytest.mark.asyncio
@_FAILURES
async def test_a_change_of_readers_sent_again_after_a_failed_embedding_embeds_again(monkeypatch, failure):
    """The stored metadata already holds the new readers; the row still says whom its context was written for."""
    embed = AsyncMock(**failure)
    kb = _enriched_kb(monkeypatch, embed)
    change = {"visibility": "private"}

    first = await kb.update_fact("fact-1", metadata=change)
    stored = json.dumps({**_CHUNK, **change}).encode("utf-8")
    kb.redis_client.hgetall.return_value = {**kb.redis_client.hgetall.return_value, b"metadata": stored}
    embed.side_effect, embed.return_value = None, _NEW_VECTOR
    second = await kb.update_fact("fact-1", metadata=change)

    assert first["search_stale"]
    assert second == {"status": "success", "fact_id": "fact-1", "action": "updated"}
    assert kb.vector_store.rows["fact-1"][2] == _NEW_VECTOR


@pytest.mark.asyncio
@pytest.mark.parametrize("failing", ["metadata", "vector"])
async def test_a_row_that_cannot_be_written_stays_and_a_resend_embeds(monkeypatch, failing):
    kb = _enriched_kb(monkeypatch, AsyncMock(return_value=_NEW_VECTOR))
    write, failures = kb.vector_store._update, [RuntimeError("write refused")]

    def update(ids, metadatas, embeddings=None):
        if failures and (embeddings is None) == (failing == "metadata"):
            raise failures.pop()
        write(ids, metadatas, embeddings)

    kb.vector_store.update.side_effect = update
    change = {"visibility": "private"}

    first = await kb.update_fact("fact-1", metadata=change)

    document, row, vector = kb.vector_store.rows["fact-1"]
    assert first["search_stale"] and first["status"] == "success"
    assert (document, vector, row["has_context"]) == ("unchanged content", _OLD_VECTOR, True)
    assert row["context_group"] == context_group(_CHUNK) and row["visibility"] == "private"

    stored = json.dumps({**_CHUNK, **change}).encode("utf-8")
    kb.redis_client.hgetall.return_value = {**kb.redis_client.hgetall.return_value, b"metadata": stored}
    second = await kb.update_fact("fact-1", metadata=change)

    assert second == {"status": "success", "fact_id": "fact-1", "action": "updated"}
    assert kb.vector_store.rows["fact-1"][1]["has_context"] is False
    assert kb.vector_store.rows["fact-1"][2] == _NEW_VECTOR


@pytest.mark.asyncio
async def test_a_success_leaves_no_old_row_of_this_fact_and_every_row_of_another(monkeypatch):
    """Chunk 0's fact id is the document id, so the other chunks name it in ``document_id``."""
    kb = _enriched_kb(monkeypatch, AsyncMock(return_value=_NEW_VECTOR))
    rows = kb.vector_store.rows
    rows["uuid-1"] = ["unchanged content", {"fact_id": "fact-1", "document_id": "fact-1"}, _OLD_VECTOR]
    rows["uuid-2"] = ["older content", {"document_id": "fact-1"}, _OLD_VECTOR]
    rows["fact-1__chunk1"] = ["next chunk", {"fact_id": "fact-1__chunk1", "document_id": "fact-1"}, _OLD_VECTOR]

    assert (await kb.update_fact("fact-1", metadata={"document_id": "fact-1"}))["status"] == "success"

    assert sorted(rows) == ["fact-1", "fact-1__chunk1"]
    assert rows["fact-1"][2] == _NEW_VECTOR


@pytest.mark.asyncio
async def test_a_waiting_write_is_discarded_before_the_row_is_written(monkeypatch):
    kb = _enriched_kb(monkeypatch, AsyncMock(return_value=_NEW_VECTOR))
    buffer = (await facts_module.current_space(kb)).write_buffer
    buffer.discard.side_effect = lambda _id: kb.vector_store.update.assert_not_called()

    await kb.update_fact("fact-1", metadata={"visibility": "private"})

    buffer.discard.assert_awaited_once_with("fact-1")
    assert kb.vector_store.rows["fact-1"][2] == _NEW_VECTOR


@pytest.mark.asyncio
async def test_a_new_text_without_an_embedding_removes_the_row_even_when_rows_cannot_be_read(monkeypatch):
    kb = _enriched_kb(monkeypatch, AsyncMock(return_value=[]))
    kb.vector_store.get = MagicMock(side_effect=RuntimeError("read failed"))

    result = await kb.update_fact("fact-1", content="new text")

    assert result["status"] == "error"  # whether older rows are left is not known
    assert kb.vector_store.rows == {}


def _document_rows(kb: _KB) -> dict:
    """Chunk 0, an older row of it, and another chunk, all after a metadata update wrote the document id."""
    rows = kb.vector_store.rows
    rows["fact-1"][1]["document_id"] = "fact-1"
    rows["uuid-1"] = ["unchanged content", {"document_id": "fact-1"}, _OLD_VECTOR]
    rows["fact-1__chunk1"] = ["next chunk", {"fact_id": "fact-1__chunk1", "document_id": "fact-1"}, _OLD_VECTOR]
    return rows


@pytest.mark.asyncio
async def test_deleting_chunk_0_leaves_the_rows_of_the_other_chunks(monkeypatch):
    """#24644: chunk 0's fact id is the document id."""
    kb = _enriched_kb(monkeypatch, AsyncMock(return_value=_NEW_VECTOR))
    rows = _document_rows(kb)

    await delete_fact_vector(kb.vector_store, "fact-1")

    assert list(rows) == ["fact-1__chunk1"]


@pytest.mark.asyncio
async def test_a_new_text_of_chunk_0_leaves_the_rows_of_the_other_chunks(monkeypatch):
    kb = _enriched_kb(monkeypatch, AsyncMock(return_value=_NEW_VECTOR))
    rows = _document_rows(kb)

    assert (await kb.update_fact("fact-1", content="new text"))["status"] == "success"

    assert sorted(rows) == ["fact-1", "fact-1__chunk1"]
    assert rows["fact-1"][0] == "new text"


@pytest.mark.asyncio
@_FAILURES
async def test_a_new_text_without_an_embedding_leaves_no_row_with_the_old_text(monkeypatch, failure):
    kb = _enriched_kb(monkeypatch, AsyncMock(**failure))

    result = await kb.update_fact("fact-1", content="new text")

    assert result["status"] == "success" and result["search_stale"]
    assert kb.vector_store.rows == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [{"visibility": "private"}, {"document_id": "doc-2"}, {"shared_with": ["u2"]}],
    ids=lambda c: next(iter(c)),
)
async def test_rows_that_cannot_be_read_are_answered_as_search_behind_and_repaired_by_a_resend(change):
    kb = _KB(_CHUNK)
    _vector_row(kb, _CHUNK)
    rows, failures = kb.vector_store._collection.get.side_effect, [RuntimeError("read failed")]

    def get(**kwargs):
        if failures:
            raise failures.pop()  # only the first read: the metadata sync after it goes through
        return rows(**kwargs)

    kb.vector_store._collection.get.side_effect = get
    kb._revectorize_fact = AsyncMock()

    first = await kb.update_fact("fact-1", metadata=change)
    stored = json.dumps({**_CHUNK, **change}).encode("utf-8")
    kb.redis_client.hgetall.return_value = {**kb.redis_client.hgetall.return_value, b"metadata": stored}
    second = await kb.update_fact("fact-1", metadata=change)

    assert first["status"] == "error" and first["search_stale"]
    assert second["status"] == "success"
    kb._revectorize_fact.assert_awaited_once()


def test_an_enum_member_and_its_stored_string_are_one_group():
    members = {"visibility": VisibilityLevel.PRIVATE, "access_level": AccessLevel.USER_CONTENT}
    stored = {"visibility": "private", "access_level": "user"}

    assert context_group({**_CHUNK, **members}) == context_group({**_CHUNK, **stored})
