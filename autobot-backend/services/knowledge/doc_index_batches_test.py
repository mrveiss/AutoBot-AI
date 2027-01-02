# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One document's pieces are embedded together and stored with one call per batch (#24626)."""

import asyncio
import logging
import math
import threading

import pytest

from knowledge.platform_docs import PLATFORM_DOCS_GRANT
from services.knowledge import doc_index_batches as batching
from services.knowledge import doc_index_orphans
from services.knowledge.doc_index_store_guard import EmbedProgress
from services.knowledge.doc_indexer import DocIndexerService

REL = "docs/test.md"
_reindex = doc_index_orphans.reindex_file.__wrapped__  # without the cache invalidation around it


class _Model:
    """Stand-in embedding model: a batch raises what *refuses* says of one of its texts."""

    def __init__(self, refuses=lambda _text: None) -> None:
        self.calls: list[list[str]] = []
        self._refuses = refuses

    def get_text_embedding_batch(self, texts: list[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        for text in texts:
            if error := self._refuses(text):
                raise error
        return [[0.1] * 4 for _ in texts]


class _Store:
    """Stand-in collection: rows by id; an upsert naming an id in *refused* stores nothing."""

    def __init__(self, refused: set[str] | None = None) -> None:
        self.rows: dict[str, dict] = {}
        self.upserts: list[list[str]] = []
        self.deleted: list[str] = []
        self.refused = refused or set()

    def upsert(self, ids, embeddings, documents, metadatas) -> None:
        self.upserts.append(list(ids))
        if self.refused & set(ids):
            raise RuntimeError("store error")
        self.rows.update(zip(ids, metadatas))

    def get(self, where=None, include=None, limit=None, offset=None, ids=None) -> dict:
        found = [(i, m) for i, m in self.rows.items() if not where or m["file_path"] == where["file_path"]]
        found = found[offset or 0 :][:limit]
        return {"ids": [i for i, _ in found], "metadatas": [m for _, m in found]}

    def delete(self, ids) -> None:
        self.deleted.extend(ids)
        for i in ids:
            self.rows.pop(i, None)


def _indexer(model: _Model, store: _Store) -> DocIndexerService:
    indexer = DocIndexerService.__new__(DocIndexerService)
    indexer._embed_model, indexer._collection = model, store
    indexer._embed_progress = EmbedProgress(interval_s=3600)
    return indexer


def _chunks(*contents: str) -> list[dict]:
    return [
        {"content": text, "section": f"s{n}", "doc_type": "documentation", "category": "general", "title": "T"}
        for n, text in enumerate(contents)
    ]


def _pieces(*contents: str) -> list:
    return batching.pieces_for(_chunks(*contents), REL, [], 2, "run")


def _stored(model: _Model, store: _Store, *contents: str) -> set:
    return batching.store_batch(_indexer(model, store), REL, _pieces(*contents))


async def _index(model: _Model, store: _Store, *contents: str) -> int:
    indexer = _indexer(model, store)

    def _prepare(run: str) -> list:
        return batching.pieces_for(_chunks(*contents), REL, [], 2, run)

    return await _reindex(store, _prepare, lambda batch: batching.store_batch(indexer, REL, batch), REL)


async def test_a_document_with_many_pieces_takes_one_call_per_batch(monkeypatch) -> None:
    monkeypatch.setattr(batching, "BATCH_SIZE", 8)
    model, store = _Model(), _Store()

    indexed = await _index(model, store, *[f"text {n}" for n in range(50)])

    assert indexed == 50 and len(store.rows) == 50
    assert len(model.calls) == len(store.upserts) == math.ceil(50 / 8)


def test_the_metadata_and_ids_of_a_piece() -> None:
    (piece,) = _pieces("text")
    assert piece.chunk_id == piece.base == doc_index_orphans.chunk_base_id(REL, "s0", 0)
    assert piece.metadata["visibility"] == PLATFORM_DOCS_GRANT["visibility"]
    assert (piece.metadata["index_run"], piece.metadata["chunk_index"], piece.metadata["priority"]) == (
        "run",
        0,
        "high",
    )


@pytest.mark.parametrize(
    "message",
    [
        "input too large",
        "token limit exceeded",
        "sequence length 600 > 512",
        "context length",
        "input truncated",
        "the input length exceeds the context length",
    ],
)
def test_a_length_error_is_recognised(message: str) -> None:
    assert batching.is_length_error(ValueError(message))


@pytest.mark.parametrize(
    "error",
    [
        ConnectionError("connection refused"),
        KeyError("missing_key"),
        PermissionError("401 Unauthorized: invalid token"),
        RuntimeError("429 rate limit reached: token limit per minute exceeded"),
    ],
    ids=["net", "key", "login", "rate-limit"],
)
def test_another_error_is_not_a_length_error(error: Exception) -> None:
    assert not batching.is_length_error(error)


def test_only_the_too_long_piece_is_split_and_its_neighbours_stay_in_batches(caplog) -> None:
    model, store = _Model(lambda text: ValueError("input too long") if len(text) > 10 else None), _Store()
    neighbours = [f"n{n}" for n in range(7)]

    with caplog.at_level(logging.WARNING, logger=batching.logger.name):
        stored = _stored(model, store, *neighbours[:3], "a" * 8 + "b" * 8, *neighbours[3:])

    base = doc_index_orphans.chunk_base_id(REL, "s3", 3)
    assert {i[: doc_index_orphans.BASE_ID_LENGTH] for i in stored} == {
        p.base for p in _pieces(*neighbours[:3], "x", *neighbours[3:])
    }
    assert {f"{base}_L0", f"{base}_R0"} <= set(store.rows) and base not in store.rows
    half = store.rows[f"{base}_L0"]
    assert (half["chunk_id_parent"], half["split_depth"], half["chunk_id"]) == (base, 0, f"{base}_L0")
    taken = [t for call in model.calls if not any(len(t) > 10 for t in call) for t in call]
    assert sorted(taken) == sorted(neighbours + ["a" * 8, "b" * 8])  # each embedded once
    assert max(len(call) for call in model.calls[1:]) > 1  # and not one by one
    assert "Oversized" in caplog.text and REL in caplog.text


def test_a_piece_too_long_at_every_depth_is_dropped_at_depth_four() -> None:
    model, store = _Model(lambda _: ValueError("token limit exceeded")), _Store()

    assert _stored(model, store, "c" * 64) == set()

    assert store.upserts == []
    assert min(len(text) for call in model.calls for text in call) == 64 // 2**batching.MAX_SPLIT_DEPTH


def test_halves_that_are_empty_are_not_embedded() -> None:
    model, store = _Model(lambda _: ValueError("input too large")), _Store()

    assert _stored(model, store, "   ") == set()
    assert model.calls == [["   "]]
    assert _stored(model, store, "") == set()
    assert model.calls == [["   "]]


@pytest.mark.parametrize("size", [8, 32])
def test_a_model_that_is_away_costs_one_halving_and_then_raises(size: int) -> None:
    model, store = _Model(lambda _: ConnectionError("no")), _Store()

    with pytest.raises(ConnectionError):
        _stored(model, store, *[f"t{n}" for n in range(size)])

    assert len(model.calls) == int(math.log2(size)) + 1 and store.upserts == []


def test_a_store_that_is_away_costs_one_halving_and_then_raises() -> None:
    model, store = _Model(), _Store(refused={p.chunk_id for p in _pieces(*"abcdefgh")})

    with pytest.raises(RuntimeError):
        batching.store_batch(_indexer(model, store), REL, _pieces(*"abcdefgh"))

    assert len(store.upserts) == 4 and len(model.calls) == 1


async def test_a_refused_row_fails_the_document_and_keeps_its_old_rows() -> None:
    first = _pieces("a", "b")[0].chunk_id
    store = _Store(refused={first})
    store.rows = {i: {"file_path": REL} for i in (first, "f" * len(first))}

    with pytest.raises(RuntimeError):
        await _index(_Model(), store, "a", "b")

    assert store.deleted == [] and set(store.rows) >= {first, "f" * len(first)}


async def test_old_rows_of_a_piece_too_long_are_spared_and_the_rest_dropped() -> None:
    long_one = _pieces("a" * 64, "b")[0].chunk_id
    store = _Store()
    store.rows = {i: {"file_path": REL} for i in (long_one, "f" * len(long_one))}
    model = _Model(lambda text: ValueError("input too long") if "a" in text else None)

    assert await _index(model, store, "a" * 64, "b") == 1

    assert store.deleted == ["f" * len(long_one)]


async def test_rows_another_writer_marked_in_the_meantime_are_not_dropped() -> None:
    class _Overwritten(_Store):
        def upsert(self, ids, embeddings, documents, metadatas) -> None:
            super().upsert(ids, embeddings, documents, [{**m, "index_run": "another"} for m in metadatas])

    store = _Overwritten()
    await _index(_Model(), store, "a", "b")

    assert await _index(_Model(), store, "a", "b") == 2

    assert store.deleted == [] and len(store.rows) == 2


async def test_old_rows_are_dropped_only_after_the_new_ones_are_stored() -> None:
    order = []

    class _Ordered(_Store):
        def upsert(self, *args, **kwargs) -> None:
            order.append("upsert")
            super().upsert(*args, **kwargs)

        def delete(self, ids) -> None:
            order.append("delete")
            super().delete(ids)

    store = _Ordered()
    store.rows = {"0" * 16: {"file_path": REL, "index_run": "old"}}

    await _index(_Model(), store, "a")

    assert order == ["upsert", "delete"]


async def test_the_claim_is_asked_before_every_batch(monkeypatch) -> None:
    monkeypatch.setattr(batching, "BATCH_SIZE", 2)
    store, asked = _Store(), []

    async def _lost_after_the_first() -> None:
        asked.append(len(store.upserts))
        if store.upserts:
            raise asyncio.CancelledError("the claim on the sync entry is lost")

    monkeypatch.setattr(doc_index_orphans, "raise_if_claim_lost", _lost_after_the_first)

    with pytest.raises(asyncio.CancelledError):
        await _index(_Model(), store, "a", "b", "c", "d")

    assert asked == [0, 1] and len(store.upserts) == 1 and store.deleted == []


async def test_the_loop_is_free_while_a_batch_is_embedded() -> None:
    entered, loop_ran = threading.Event(), threading.Event()

    def _wait(_text: str) -> None:
        entered.set()
        assert loop_ran.wait(5), "the event loop did not run while the batch was embedded"

    running = asyncio.create_task(_index(_Model(_wait), _Store(), "a"))
    assert await asyncio.to_thread(entered.wait, 5)
    loop_ran.set()

    assert await running == 1
