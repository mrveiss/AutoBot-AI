# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A context reindex works only on the knowledge base's collection, with its embeddings, and says what failed (#23802).

The stores, the fact records, the knowledge base, its embedding function and the context generator are
stand-ins: no ChromaDB or database is opened and no model is called. Rows are shaped as the vector writer
leaves them, with ``"None"`` in the three reference keys; the fact record holds the real document id.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi import BackgroundTasks, HTTPException

import knowledge_factory
from api import knowledge_vectorization as vectorization
from autobot_shared.ssot_config import config
from knowledge import fact_store, facts, reindex_collection, retrieval_invalidation
from knowledge.pipeline.cognifiers import context_generator
from knowledge.reindex_source import context_group
from knowledge.schemas import ReindexWithContextRequest

pytestmark = pytest.mark.asyncio

_DRIVER_TEXT = "driver text that must stay in the log"
_OWN_PATH = "own-store"
_KB = "autobot_memory"


class _Collection:
    name = _KB
    _embedding_function = None  # as ChromaDB leaves a collection opened without one; the KB model embeds

    def __init__(self, *texts: str, broken: bool = False, owners: tuple = ()) -> None:
        self.rows: dict = {}
        self.facts: dict = {}
        self.writes: list = []
        self.quarantined: set = set()
        self.lookups = 0
        self._broken = broken
        for index, text in enumerate(texts):
            self.put_row(text, owner_id=owners[index] if owners else "owner-a", chunk_index=index)

    def put_row(self, text: str, **record) -> str:
        row_id = str(uuid4())
        absent = {"document_id": "None", "doc_id": "None", "ref_doc_id": "None"}
        self.rows[row_id] = (text, {"fact_id": row_id, **absent})
        metadata = {"document_id": "doc-1", "visibility": "private", **record}
        self.facts[row_id] = {"fact_id": row_id, "content": text, "metadata": metadata}
        return row_id

    async def get(self, ids=None, include=(), where=None, limit=None, offset=0, **_kwargs):
        if self._broken:
            raise RuntimeError(_DRIVER_TEXT)
        hidden = self.quarantined if where is not None else set()
        found = [i for i in (ids if ids is not None else self.rows) if i in self.rows and i not in hidden]
        found = found[offset or 0 :][:limit]
        return {
            "ids": found,
            "documents": [self.rows[i][0] for i in found],
            "metadatas": [dict(self.rows[i][1]) for i in found],
            "embeddings": [[0.0, 0.0, 0.0] for _ in found],
        }

    async def update(self, **kwargs):
        self.writes.append(kwargs)

    async def iter_facts(self, _batch_size, *, where=()):
        self.lookups += 1
        yield [dict(fact) for fact in self.facts.values()]


class _Client:
    def __init__(self, held: dict, *, broken: bool = False) -> None:
        self.held, self.asked, self._broken = held, [], broken

    async def get_collection_or_none(self, name):
        self.asked.append(name)
        if self._broken:
            raise RuntimeError(_DRIVER_TEXT)
        return self.held.get(name)


class _Cognifier:
    """Gives every chunk a context, except one whose text says it gets none."""

    seen: list = []

    @staticmethod
    def is_enabled() -> bool:
        return True

    async def summarize(self, context):
        self.seen.append((context.document_id, [chunk.content for chunk in context.chunks]))
        return "summary"

    async def enrich(self, chunks, _summary):
        for chunk in chunks:
            enriched = "no context" not in chunk.content
            chunk.metadata["contextual_text"] = f"context {chunk.content}" if enriched else ""
            chunk.metadata["has_context"] = enriched


def _setup(monkeypatch, default: _Client, own: _Client | None = None, *, running: bool = True, vector=None):
    """*default* is the default store; *own*, when given, is a separate store of the knowledge base."""

    async def client(db_path: str = ""):
        return own if db_path == _OWN_PATH else default

    embed = AsyncMock(return_value=[1.0, 2.0, 3.0] if vector is None else vector)
    kb = SimpleNamespace(chromadb_collection=_KB, embedding_model_name="kb-model", _space_checked_at=float("inf"))
    monkeypatch.setattr(reindex_collection, "get_async_default_client", client)
    monkeypatch.setattr(reindex_collection, "own_store_path", lambda: _OWN_PATH)
    monkeypatch.setattr(reindex_collection, "is_separate_store", lambda _path: own is not None)
    monkeypatch.setattr(knowledge_factory, "peek_knowledge_base", lambda: kb if running else None)
    monkeypatch.setattr(facts, "_generate_embedding_with_npu_fallback", embed)
    monkeypatch.setattr(retrieval_invalidation, "invalidate_retrieval_caches", AsyncMock(return_value=True))
    monkeypatch.setattr(vectorization, "ContextGeneratorCognifier", _Cognifier)
    monkeypatch.setattr(_Cognifier, "seen", [])
    used = (own or default).held.get(_KB)
    if used is not None:
        monkeypatch.setattr(fact_store, "iter_facts", used.iter_facts)
    monkeypatch.setitem(vectorization._reindex_state, "is_running", False)
    return embed


async def _task_error(name: str = _KB, batch_size: int = 10) -> str | None:
    await vectorization._reindex_with_context_task(name, batch_size)
    return vectorization._reindex_state["error"]


async def _refused(name: str | None) -> tuple[HTTPException, BackgroundTasks]:
    tasks = BackgroundTasks()
    with pytest.raises(HTTPException) as refused:
        await vectorization.reindex_with_context(
            request=ReindexWithContextRequest(collection_name=name), background_tasks=tasks, _admin=True
        )
    return refused.value, tasks


def _state(key: str):
    return vectorization._reindex_state[key]


async def test_only_the_vector_and_the_new_keys_are_written(monkeypatch):
    collection = _Collection("alpha")
    embed = _setup(monkeypatch, _Client({_KB: collection}))

    assert await _task_error() is None

    (written,) = collection.writes
    assert set(written) == {"ids", "metadatas", "embeddings"}  # the stored text is not sent
    (row,) = written["metadatas"]
    assert row == {
        "has_context": True,
        "context_group": context_group(next(iter(collection.facts.values()))["metadata"]),
    }
    assert written["embeddings"] == [[1.0, 2.0, 3.0]]
    embed.assert_awaited_once_with("context alpha\n\nalpha", model_name="kb-model")


@pytest.mark.parametrize("vector", [[], [1.0, 2.0]], ids=["empty", "wrong length"])
async def test_an_unusable_embedding_writes_nothing_and_is_reported(monkeypatch, vector):
    collection = _Collection("alpha", "beta")
    _setup(monkeypatch, _Client({_KB: collection}), vector=vector)

    assert await _task_error() == "2 of 2 chunks could not be enriched."
    assert collection.writes == []


async def test_an_embedding_call_that_fails_writes_nothing_and_is_reported(monkeypatch):
    collection = _Collection("alpha")
    embed = _setup(monkeypatch, _Client({_KB: collection}))
    embed.side_effect = RuntimeError(_DRIVER_TEXT)

    assert await _task_error() == "1 of 1 chunks could not be enriched."
    assert collection.writes == []


async def test_a_partial_failure_is_not_a_clean_run(monkeypatch):
    collection = _Collection("alpha", "no context here")
    _setup(monkeypatch, _Client({_KB: collection}))

    assert await _task_error() == "1 of 2 chunks could not be enriched."
    assert [len(w["ids"]) for w in collection.writes] == [1]


@pytest.mark.parametrize(
    "records",
    [
        ({"owner_id": "owner-a"}, {"owner_id": "owner-b"}),
        ({"visibility": "private"}, {"visibility": "public"}),
        ({"document_id": "doc-1"}, {"document_id": "doc-2"}),
        ({"shared_with": ["u1"]}, {"shared_with": ["u2"]}),
        ({"group_ids": "g1"}, {"group_ids": "g1,g2"}),
        ({"organization_id": "org-1"}, {"organization_id": "org-2"}),
        ({"access_level": "user"}, {"access_level": "general"}),
    ],
    ids=["owner", "visibility", "document", "shared_with", "group_ids", "organisation", "access level"],
)
async def test_no_summary_spans_two_documents_or_sets_of_readers(monkeypatch, records):
    collection = _Collection()
    for text, record in zip(("alpha", "beta"), records):
        collection.put_row(text, **{"owner_id": "owner-a", **record})
    _setup(monkeypatch, _Client({_KB: collection}))

    assert await _task_error() is None

    assert sorted(texts for _, texts in _Cognifier.seen) == [["alpha"], ["beta"]]
    assert len({document_id for document_id, _ in _Cognifier.seen}) == 2


async def test_a_document_spread_over_batches_is_summarised_once_in_its_own_order(monkeypatch):
    collection = _Collection()
    collection.put_row("second", chunk_index=1)
    collection.put_row("third", chunk_index=2)
    collection.put_row("first", chunk_index=0)
    _setup(monkeypatch, _Client({_KB: collection}))

    assert await _task_error(batch_size=1) is None

    assert [texts for _, texts in _Cognifier.seen] == [["first", "second", "third"]]
    assert _state("enriched_count") == 3


async def test_the_same_readers_written_two_ways_are_one_group(monkeypatch):
    collection = _Collection()
    collection.put_row("alpha", chunk_index=0, shared_with=["u2", "u1"])
    collection.put_row("beta", chunk_index=1, shared_with="u1,u2", access_level="user")
    _setup(monkeypatch, _Client({_KB: collection}))

    await _task_error()

    assert [texts for _, texts in _Cognifier.seen] == [["alpha", "beta"]]


@pytest.mark.parametrize(
    "record",
    [{"verification_status": "rejected"}, {"superseded_pending": True}, {"valid_until": "2000-01-01T00:00:00Z"}],
    ids=["rejected", "superseded", "expired"],
)
async def test_a_chunk_search_withholds_is_left_out_of_the_summary(monkeypatch, record):
    collection = _Collection("alpha")
    collection.put_row("withheld", chunk_index=1, **record)
    _setup(monkeypatch, _Client({_KB: collection}))

    assert await _task_error() is None

    assert [texts for _, texts in _Cognifier.seen] == [["alpha"]]
    assert _state("skipped") == {"withheld": 1}


async def test_an_enriched_sibling_is_summarised_and_not_written_again(monkeypatch):
    collection = _Collection("alpha", "beta")
    first = next(iter(collection.rows))
    collection.rows[first] = ("an earlier context\n\nalpha", {**collection.rows[first][1], "has_context": True})
    _setup(monkeypatch, _Client({_KB: collection}))
    original = collection.get

    async def get(where=None, **kwargs):
        found = await original(where=where, **kwargs)
        if where and "has_context" in str(where):
            found["ids"] = [i for i in found["ids"] if i != first]
        return found

    collection.get = get

    assert await _task_error() is None

    assert [texts for _, texts in _Cognifier.seen] == [["alpha", "beta"]]
    assert [len(w["ids"]) for w in collection.writes] == [1] and first not in collection.writes[0]["ids"]


async def test_a_batch_that_cannot_be_read_means_no_document_is_enriched(monkeypatch):
    collection = _Collection("alpha", "beta")
    _setup(monkeypatch, _Client({_KB: collection}))
    calls: list = []

    async def second_lookup_fails(batch_size, **kwargs):
        calls.append(batch_size)
        if len(calls) == 2:
            raise RuntimeError(_DRIVER_TEXT)
        async for batch in collection.iter_facts(batch_size, **kwargs):
            yield batch

    monkeypatch.setattr(fact_store, "iter_facts", second_lookup_fails)

    error = await _task_error(batch_size=1)

    assert "nothing was enriched" in error and _DRIVER_TEXT not in error
    assert _Cognifier.seen == [] and collection.writes == []


async def test_a_collection_that_moves_ends_the_run(monkeypatch):
    collection = _Collection()
    collection.put_row("alpha", document_id="doc-1")
    collection.put_row("beta", document_id="doc-2")
    embed = _setup(monkeypatch, _Client({_KB: collection}))
    monkeypatch.setattr(
        reindex_collection, "_bound_space", AsyncMock(side_effect=[_space(_KB), _space("moved"), _space(_KB)])
    )

    assert await _task_error() == "The knowledge base moved to another collection during the reindex."
    assert len(_Cognifier.seen) == 1 and collection.writes == []
    embed.assert_not_awaited()


def _space(name: str) -> SimpleNamespace:
    return SimpleNamespace(collection=name, model="kb-model")


async def test_a_cancel_keeps_the_batches_already_written(monkeypatch):
    collection = _Collection("alpha", "beta")
    embed = _setup(monkeypatch, _Client({_KB: collection}))
    embed.side_effect = [[1.0, 2.0, 3.0], asyncio.CancelledError()]

    with pytest.raises(asyncio.CancelledError):
        await vectorization._reindex_with_context_task(_KB, 1)

    assert [len(w["ids"]) for w in collection.writes] == [1]
    assert len(_Cognifier.seen) == 1


async def test_the_fact_records_of_a_batch_are_read_in_one_query(monkeypatch):
    collection = _Collection("alpha", "beta", "gamma")
    _setup(monkeypatch, _Client({_KB: collection}))

    await _task_error()

    assert collection.lookups == 3  # grouping, the group, and before the write


def _no_document(collection: _Collection, row_id: str) -> None:
    del collection.facts[row_id]["metadata"]["document_id"]


def _absent_document(collection: _Collection, row_id: str) -> None:
    collection.facts[row_id]["metadata"]["document_id"] = "None"


def _no_fact(collection: _Collection, row_id: str) -> None:
    del collection.facts[row_id]


def _quarantined_fact(collection: _Collection, row_id: str) -> None:
    collection.facts[row_id]["metadata"]["collection"] = config.research_quarantine_collection


@pytest.mark.parametrize(
    "prepare, reason",
    [
        (_no_document, "no_document"),
        (_absent_document, "no_document"),
        (_no_fact, "fact_not_found"),
        (_quarantined_fact, "quarantined"),
    ],
)
async def test_a_chunk_that_is_not_to_be_enriched_is_counted_and_not_summarised(monkeypatch, prepare, reason):
    collection = _Collection("alpha")
    (row_id,) = collection.rows
    prepare(collection, row_id)
    _setup(monkeypatch, _Client({_KB: collection}))

    assert await _task_error() is None

    assert _state("skipped") == {reason: 1}
    assert _Cognifier.seen == [] and collection.writes == []


async def test_a_fact_lookup_that_fails_is_an_error_not_a_skip(monkeypatch):
    collection = _Collection("alpha", "beta")
    _setup(monkeypatch, _Client({_KB: collection}))
    monkeypatch.setattr(fact_store, "iter_facts", AsyncMock(side_effect=RuntimeError(_DRIVER_TEXT)))

    assert "nothing was enriched" in await _task_error()
    assert _state("skipped") == {} and _Cognifier.seen == []


@pytest.mark.parametrize("name", ["company_kb", "knowledge_vectors", "no_such"])
async def test_only_the_collection_in_use_is_accepted(monkeypatch, name):
    default = _Client({name: _Collection("alpha")})
    _setup(monkeypatch, default)

    refused, tasks = await _refused(name)

    assert refused.status_code == 400 and name in refused.detail
    assert tasks.tasks == []
    assert name in await _task_error(name)
    assert default.asked == []


async def test_a_request_without_a_name_means_the_knowledge_bases_collection(monkeypatch):
    _setup(monkeypatch, _Client({_KB: _Collection()}))
    tasks = BackgroundTasks()

    await vectorization.reindex_with_context(request=ReindexWithContextRequest(), background_tasks=tasks, _admin=True)

    assert tasks.tasks[0].kwargs["collection_name"] == _KB


async def test_a_missing_collection_is_named_and_not_created(monkeypatch):
    _setup(monkeypatch, _Client({}))

    refused, tasks = await _refused(None)

    assert refused.status_code == 404 and _KB in refused.detail
    assert tasks.tasks == []


async def test_the_knowledge_bases_collection_is_opened_in_its_own_store(monkeypatch):
    live, twin = _Collection("alpha"), _Collection("alpha")
    _setup(monkeypatch, _Client({_KB: twin}), _Client({_KB: live}))

    assert await _task_error() is None
    assert (len(live.writes), len(twin.writes)) == (1, 0)


@pytest.mark.parametrize("running", [True, False])
async def test_a_store_that_cannot_be_opened_is_the_tasks_error(monkeypatch, running):
    _setup(monkeypatch, _Client({}, broken=True), running=running)

    error = await _task_error()

    assert ("could not be opened" if running else "not running") in error
    assert _DRIVER_TEXT not in error
    assert _state("is_running") is False


async def test_a_client_that_cannot_be_made_is_the_tasks_error_naming_the_collection(monkeypatch):
    _setup(monkeypatch, _Client({}))
    monkeypatch.setattr(reindex_collection, "get_async_default_client", AsyncMock(side_effect=RuntimeError))

    assert await _task_error() == f"Collection '{_KB}' could not be opened."
    assert _state("is_running") is False


async def test_ids_that_cannot_be_read_are_the_tasks_error(monkeypatch):
    _setup(monkeypatch, _Client({_KB: _Collection(broken=True)}))

    assert await _task_error() == f"The chunk ids of collection '{_KB}' could not be read."
    assert _state("is_running") is False


def _edit_row(collection: _Collection, row_id: str) -> None:
    collection.rows[row_id] = ("edited", collection.rows[row_id][1])


def _delete_row(collection: _Collection, row_id: str) -> None:
    del collection.rows[row_id]


def _quarantine_row(collection: _Collection, row_id: str) -> None:
    collection.quarantined.add(row_id)


def _change_fact(**metadata):
    def change(collection: _Collection, row_id: str) -> None:
        collection.facts[row_id]["metadata"] = {**collection.facts[row_id]["metadata"], **metadata}

    return change


def _enriched_meanwhile(collection: _Collection, row_id: str) -> None:
    text, metadata = collection.rows[row_id]
    collection.rows[row_id] = (text, {**metadata, "has_context": True})


def _edit_fact(collection: _Collection, row_id: str) -> None:
    collection.facts[row_id] = {**collection.facts[row_id], "content": "edited"}


@pytest.mark.parametrize(
    "change",
    [
        _edit_row,
        _edit_fact,
        _delete_row,
        _quarantine_row,
        _quarantined_fact,
        _change_fact(owner_id="owner-b"),
        _change_fact(visibility="public"),
        _change_fact(document_id="doc-2"),
        _change_fact(shared_with=["u1"]),
        _change_fact(group_ids=["g1"]),
        _change_fact(organization_id="org-2"),
        _change_fact(access_level="general"),
        _change_fact(verification_status="rejected"),
        _enriched_meanwhile,
    ],
    ids=[
        "row text",
        "fact text",
        "deleted",
        "row quarantine",
        "fact quarantine",
        "owner",
        "visibility",
        "document",
        "shared_with",
        "group_ids",
        "organisation",
        "access level",
        "rejected",
        "enriched meanwhile",
    ],
)
async def test_a_chunk_changed_between_the_read_and_the_write_is_left_alone(monkeypatch, change):
    collection = _Collection("alpha")
    (row_id,) = collection.rows
    embed = _setup(monkeypatch, _Client({_KB: collection}))

    async def embed_after_the_change(*_args, **_kwargs):
        change(collection, row_id)
        return [1.0, 2.0, 3.0]

    embed.side_effect = embed_after_the_change

    assert await _task_error() is None
    assert _state("skipped") == {"changed_during_run": 1}
    assert collection.writes == []


async def test_the_generated_context_is_redacted_before_it_is_embedded(monkeypatch):
    collection = _Collection("alpha")
    embed = _setup(monkeypatch, _Client({_KB: collection}))

    def redact(content, metadata):
        return content.replace("context", "[redacted]"), metadata

    monkeypatch.setattr(reindex_collection, "sanitize_fact_content", redact)

    await _task_error()

    (written,) = collection.writes
    assert set(written["metadatas"][0]) == {"has_context", "context_group"}
    embed.assert_awaited_once_with("[redacted] alpha\n\nalpha", model_name="kb-model")


async def test_a_second_request_is_refused_as_soon_as_the_first_is_accepted(monkeypatch):
    _setup(monkeypatch, _Client({_KB: _Collection()}))
    await vectorization.reindex_with_context(
        request=ReindexWithContextRequest(), background_tasks=BackgroundTasks(), _admin=True
    )

    refused, tasks = await _refused(None)

    assert refused.status_code == 409 and tasks.tasks == []


async def test_a_task_that_cannot_be_queued_leaves_no_running_flag(monkeypatch):
    _setup(monkeypatch, _Client({_KB: _Collection()}))
    tasks = SimpleNamespace(add_task=Mock(side_effect=RuntimeError(_DRIVER_TEXT)))

    with pytest.raises((HTTPException, RuntimeError)):  # as the error boundary leaves it
        await vectorization.reindex_with_context(
            request=ReindexWithContextRequest(), background_tasks=tasks, _admin=True
        )

    assert _state("is_running") is False


async def test_a_cancelled_run_says_so_and_stays_cancelled(monkeypatch):
    _setup(monkeypatch, _Client({_KB: _Collection()}))
    monkeypatch.setattr(vectorization, "_run_reindex", AsyncMock(side_effect=asyncio.CancelledError))

    with pytest.raises(asyncio.CancelledError):
        await vectorization._reindex_with_context_task(_KB, 10)

    assert _state("error") == "The reindex was cancelled."
    assert _state("is_running") is False


async def test_a_summary_is_cached_under_the_group_and_its_text(monkeypatch):
    keys: list = []
    redis = SimpleNamespace(get=lambda key: keys.append(key), setex=Mock())
    monkeypatch.setattr(context_generator, "get_redis_client", lambda **_kwargs: redis)
    cognifier = context_generator.ContextGeneratorCognifier.__new__(context_generator.ContextGeneratorCognifier)
    monkeypatch.setattr(cognifier, "_call_llm_for_summary", AsyncMock(return_value=""), raising=False)

    for text, group in (("alpha", "one"), ("beta", "one"), ("alpha", "two")):
        await cognifier._get_or_create_summary(text, group)

    assert len(set(keys)) == 3
