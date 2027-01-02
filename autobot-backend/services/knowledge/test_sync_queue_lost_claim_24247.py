# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24247: a worker that lost its claim on a document stops indexing it and leaves the entry alone."""

from __future__ import annotations

import asyncio
import threading
import time
from unittest.mock import MagicMock

import pytest
from fakeredis.aioredis import FakeRedis

from autobot_shared.eventually import eventually
from services.knowledge import doc_index_batches, doc_index_orphans
from services.knowledge import sync_queue_in_work as in_work
from services.knowledge.doc_indexer import DocIndexerService
from services.knowledge.sync_queue import MAX_ATTEMPTS, DocumentSyncQueue, SyncQueueEntry, SyncReason, SyncStatus
from services.knowledge.sync_queue_entry import sync_entry_key


@pytest.fixture
def redis() -> FakeRedis:
    return FakeRedis()


@pytest.fixture
def queue(redis: FakeRedis, monkeypatch) -> DocumentSyncQueue:
    async def _the_fake():
        return redis

    made = DocumentSyncQueue()
    monkeypatch.setattr(made, "_redis", _the_fake)
    return made


async def test_a_worker_that_stood_still_writes_nothing_once_another_has_its_entry(queue, redis) -> None:
    await queue.enqueue_sync("a.md", SyncReason.CONTENT_CHANGED)
    begun, resume, written = asyncio.Event(), asyncio.Event(), []

    async def _index(_: SyncQueueEntry) -> None:
        await in_work.raise_if_claim_lost()
        written.append("first chunk")
        begun.set()
        await resume.wait()
        await in_work.raise_if_claim_lost()
        written.append("second chunk")

    first = asyncio.create_task(queue.process_one(_index))
    await begun.wait()
    (entry,) = await queue.list_entries(SyncStatus.PROCESSING)
    await redis.zadd(in_work.IN_WORK_KEY, {entry.id: time.time() - 1})
    assert await queue.return_abandoned() == 1
    second = await queue.claim_next_pending()
    resume.set()
    await first

    assert written == ["first chunk"]
    (held,) = await queue.list_entries(SyncStatus.PROCESSING)
    assert (held.id, held.claim, held.attempts) == (second.id, second.claim, 1)
    assert await queue.list_entries(SyncStatus.PENDING) == []


async def test_work_that_is_waiting_is_cancelled_when_the_claim_is_lost(queue, redis, monkeypatch) -> None:
    monkeypatch.setattr(in_work, "LEASE_S", 0.03)
    await queue.enqueue_sync("a.md", SyncReason.CONTENT_CHANGED)
    begun, ended = asyncio.Event(), []

    async def _never_ends(_: SyncQueueEntry) -> None:
        begun.set()
        try:
            await asyncio.Event().wait()
        finally:
            ended.append(True)

    first = asyncio.create_task(queue.process_one(_never_ends))
    await begun.wait()
    (entry,) = await queue.list_entries(SyncStatus.PROCESSING)
    await redis.hset(sync_entry_key(entry.id), "claim", "another-worker")
    done = await asyncio.wait_for(first, timeout=5)

    assert ended == [True] and done.id == entry.id
    (held,) = await queue.list_entries(SyncStatus.PROCESSING)
    assert (held.claim, held.attempts) == ("another-worker", 0)


async def test_the_indexer_writes_no_further_chunk_and_drops_none(queue, monkeypatch) -> None:
    answers, written, drop = iter([True, False, False]), [], MagicMock()

    async def _held(_redis, _entry) -> bool:
        return next(answers, False)

    monkeypatch.setattr(in_work, "extend", _held)
    monkeypatch.setattr(doc_index_orphans, "existing_ids", lambda *_: {"old"})
    monkeypatch.setattr(doc_index_orphans, "drop_stale_chunks", drop)
    pieces = [_piece("s0"), _piece("s1")]
    monkeypatch.setattr(doc_index_batches, "BATCH_SIZE", 1)

    def _store(batch) -> set:
        written.extend(piece.chunk_id for piece in batch)
        return {piece.chunk_id for piece in batch}

    async def _index() -> None:
        reindex = doc_index_orphans.reindex_file.__wrapped__  # without the cache invalidation around it
        await reindex(MagicMock(), lambda _run: pieces, _store, "a.md")

    await queue.enqueue_sync("a.md", SyncReason.CONTENT_CHANGED)
    entry = await queue.claim_next_pending()
    with pytest.raises(in_work.ClaimLost):
        await in_work.run_while_held(await queue._redis(), entry, _index)

    assert written == ["s0"]
    drop.assert_not_called()


async def test_a_thread_that_splits_a_chunk_writes_no_further_piece_once_the_claim_is_lost(queue, monkeypatch) -> None:
    written, first_written, given_up, ended = [], threading.Event(), threading.Event(), threading.Event()
    indexer = DocIndexerService.__new__(DocIndexerService)

    def _embed(texts: list) -> list:
        if any(len(text) > 4 for text in texts):
            raise ValueError("input too long")
        return [[0.0] for _ in texts]

    def _after_the_first_row() -> None:  # between two writes: the second comes after the claim is gone
        first_written.set()
        given_up.wait(5)

    indexer._embed_model = MagicMock(get_text_embedding_batch=_embed)
    indexer._collection = MagicMock(upsert=lambda ids, **_: written.extend(ids))
    indexer._embed_progress = MagicMock(tick=_after_the_first_row)
    monkeypatch.setattr(doc_index_batches, "BATCH_SIZE", 1)

    def _split() -> None:
        try:
            doc_index_batches.store_batch(indexer, "a.md", [_piece("c1", "abcdefgh")])
        finally:
            ended.set()

    async def _index() -> None:
        await asyncio.to_thread(_split)

    await queue.enqueue_sync("a.md", SyncReason.CONTENT_CHANGED)
    entry = await queue.claim_next_pending()
    redis = await queue._redis()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(in_work, "LEASE_S", 0.3)
        running = asyncio.create_task(in_work.run_while_held(redis, entry, _index))
        assert await asyncio.to_thread(first_written.wait, 5)
        await redis.hset(sync_entry_key(entry.id), "claim", "another-worker")
        with pytest.raises(in_work.ClaimLost):
            await asyncio.wait_for(running, timeout=5)
    given_up.set()
    assert await asyncio.to_thread(ended.wait, 5)

    assert written == ["c1_L0"]


class _CutOff:
    """A worker that Redis does not answer for a while; meanwhile its time passes and another one takes the entry."""

    def __init__(self, queue: DocumentSyncQueue, monkeypatch) -> None:
        self.queue, self.no_answer, self.resume = queue, threading.Event(), threading.Event()
        extend = in_work.extend

        async def _extend(redis, entry) -> bool:
            if self.no_answer.is_set():
                raise ConnectionError("no answer")
            return await extend(redis, entry)

        monkeypatch.setattr(in_work, "LEASE_S", 0.3)
        monkeypatch.setattr(in_work, "extend", _extend)

    def stand_still(self) -> None:
        """In the worker's thread: from here to :attr:`resume` nothing moves the entry's time on."""
        self.no_answer.set()
        self.resume.wait(5)

    async def taken_by_another(self) -> SyncQueueEntry:
        async with asyncio.timeout(5):
            await asyncio.to_thread(self.no_answer.wait, 5)
            while await self.queue.return_abandoned() == 0:
                await asyncio.sleep(0.01)
        return await self.queue.claim_next_pending()


def _piece(chunk_id: str, content: str = "text") -> doc_index_batches.Piece:
    return doc_index_batches.Piece(chunk_id, content, {}, chunk_id)


def _store_one(indexer: DocIndexerService) -> set:
    return doc_index_batches.store_batch(indexer, "a.md", [_piece("c1")])


def _one_chunk_indexer(embed, upsert) -> DocIndexerService:
    indexer = DocIndexerService.__new__(DocIndexerService)
    indexer._embed_progress = MagicMock()
    indexer._embed_model = MagicMock(get_text_embedding_batch=lambda texts: [embed(text) for text in texts])
    indexer._collection = MagicMock(upsert=upsert)
    return indexer


async def _left_alone(queue, second: SyncQueueEntry) -> bool:
    (held,) = await queue.list_entries(SyncStatus.PROCESSING)
    return (held.claim, held.attempts) == (second.claim, second.attempts)


async def test_an_embedding_that_outlives_the_time_of_its_entry_is_not_written(queue, monkeypatch) -> None:
    """No request tells the first worker that it lost the entry; its own clock does."""
    cut, upsert = _CutOff(queue, monkeypatch), MagicMock()
    indexer = _one_chunk_indexer(lambda _: cut.stand_still() or [0.0], upsert)
    await queue.enqueue_sync("a.md", SyncReason.CONTENT_CHANGED)

    first = asyncio.create_task(queue.process_one(lambda _: asyncio.to_thread(_store_one, indexer)))
    second = await cut.taken_by_another()
    cut.resume.set()
    await asyncio.wait_for(first, timeout=5)

    upsert.assert_not_called()
    assert await _left_alone(queue, second)


async def test_rows_are_not_dropped_once_another_worker_may_have_written_them(queue, monkeypatch) -> None:
    """The delete starts late; by then an old ID may be a row of the other worker's."""
    cut, collection = _CutOff(queue, monkeypatch), MagicMock()
    delete_rows = doc_index_orphans._delete_rows

    def _late(rows_of, ids) -> None:
        cut.stand_still()
        delete_rows(rows_of, ids)

    monkeypatch.setattr(doc_index_orphans, "existing_ids", lambda *_: {"old"})
    monkeypatch.setattr(doc_index_orphans, "_delete_rows", _late)
    reindex = doc_index_orphans.reindex_file.__wrapped__  # without the cache invalidation around it
    await queue.enqueue_sync("a.md", SyncReason.CONTENT_CHANGED)

    first = asyncio.create_task(
        queue.process_one(lambda _: reindex(collection, lambda _: [_piece("s")], lambda _: {"s"}, "a.md"))
    )
    second = await cut.taken_by_another()
    cut.resume.set()
    await asyncio.wait_for(first, timeout=5)

    collection.delete.assert_not_called()
    assert await _left_alone(queue, second)


@pytest.mark.parametrize("answers_again", [True, False], ids=["loss-confirmed", "redis-silent"])
async def test_a_write_that_ends_after_its_time_has_the_document_indexed_once_more(
    queue, monkeypatch, answers_again
) -> None:
    """The store takes the late write, over what the other worker wrote and finished."""
    cut = _CutOff(queue, monkeypatch)
    indexer = _one_chunk_indexer(lambda _: [0.0], lambda **_: cut.stand_still())
    await queue.enqueue_sync("a.md", SyncReason.CONTENT_CHANGED)

    first = asyncio.create_task(queue.process_one(lambda _: asyncio.to_thread(_store_one, indexer)))
    second = await cut.taken_by_another()
    await queue.mark_done(second.id, claim=second.claim)
    if answers_again:
        cut.no_answer.clear()
    cut.resume.set()
    await asyncio.wait_for(first, timeout=5)

    (again,) = await queue.list_entries(SyncStatus.PENDING)
    assert again.document_path == "a.md" and again.id != second.id


async def test_work_whose_claim_could_not_be_confirmed_goes_back_to_the_queue(queue, monkeypatch) -> None:
    """Nobody took the entry: no attempt is counted, and the worker goes on with the next one."""
    cut, upsert = _CutOff(queue, monkeypatch), MagicMock()
    indexer = _one_chunk_indexer(lambda _: cut.stand_still() or [0.0], upsert)
    await queue.enqueue_sync("a.md", SyncReason.CONTENT_CHANGED)

    first = asyncio.create_task(queue.process_one(lambda _: asyncio.to_thread(_store_one, indexer)))
    assert await asyncio.to_thread(cut.no_answer.wait, 5)
    (entry,) = await queue.list_entries(SyncStatus.PROCESSING)
    until = time.time() + in_work.LEASE_S  # no request that went through before gave it longer
    await eventually(lambda: time.time() > until)
    cut.resume.set()
    await asyncio.wait_for(first, timeout=5)

    upsert.assert_not_called()
    (waiting,) = await queue.list_entries(SyncStatus.PENDING)
    assert (waiting.id, waiting.attempts) == (entry.id, entry.attempts)


async def test_work_that_something_in_it_cancelled_counts_as_a_failed_attempt(queue) -> None:
    """Handed back without a count, the document would come back without end."""

    async def _cancelled(_: SyncQueueEntry) -> None:
        raise asyncio.CancelledError

    entry = await queue.enqueue_sync("a.md", SyncReason.CONTENT_CHANGED)
    for _ in range(MAX_ATTEMPTS):
        await queue.process_one(_cancelled)

    (parked,) = await queue.list_entries(SyncStatus.FAILED)
    assert (parked.id, parked.attempts) == (entry.id, MAX_ATTEMPTS)
    assert await queue.list_entries(SyncStatus.PENDING) == []


@pytest.mark.parametrize(
    "ended, waiting", [("in-work", [1]), ("done", [1]), ("failed", []), ("failed-later", [])], ids=str
)
async def test_the_run_after_a_late_write_goes_on_with_the_count(queue, monkeypatch, ended, waiting) -> None:
    """A document that loses its worker each time is parked in the end, and a late write does not bring it back."""
    await queue.enqueue_sync("a.md", SyncReason.CONTENT_CHANGED)
    first = await queue.claim_next_pending()
    monkeypatch.setattr(in_work, "LEASE_S", -1)  # its time has passed
    await in_work.extend(await queue._redis(), first)
    assert await queue.return_abandoned() == 1
    second = await queue.claim_next_pending()
    if ended.startswith("failed"):
        monkeypatch.setattr("services.knowledge.sync_queue.MAX_ATTEMPTS", 1)

    if ended == "failed":
        await queue.mark_failed(second.id, "broken", second.claim)
    if ended == "done":
        await queue.mark_done(second.id, claim=second.claim)
    await queue._index_again(first)
    if ended == "failed-later":
        await queue.mark_failed(second.id, "broken", second.claim)
    if ended == "in-work":
        await queue.mark_done(second.id, claim=second.claim)

    assert [entry.attempts for entry in await queue.list_entries(SyncStatus.PENDING)] == waiting


async def test_contrast_an_edit_beside_a_late_write_starts_a_new_count(queue) -> None:
    await queue.enqueue_sync("a.md", SyncReason.CONTENT_CHANGED)
    entry = await queue.claim_next_pending()
    await queue.enqueue_sync("a.md", SyncReason.CONTENT_CHANGED)
    await queue._index_again(entry)
    for _ in range(MAX_ATTEMPTS):
        await queue.mark_failed(entry.id, "broken")

    (again,) = await queue.list_entries(SyncStatus.PENDING)
    assert (again.id != entry.id, again.attempts) == (True, 0)
