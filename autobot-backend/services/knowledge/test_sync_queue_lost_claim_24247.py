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

from services.knowledge import doc_index_orphans
from services.knowledge import sync_queue_in_work as in_work
from services.knowledge.doc_indexer import DocIndexerService
from services.knowledge.sync_queue import DocumentSyncQueue, SyncQueueEntry, SyncReason, SyncStatus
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
    chunks = [{"section": "s0"}, {"section": "s1"}]

    def _index_chunk(chunk, *_) -> bool:
        written.append(chunk["section"])
        return True

    async def _index() -> None:
        reindex = doc_index_orphans.reindex_file.__wrapped__  # without the cache invalidation around it
        await reindex(MagicMock(), _index_chunk, chunks, "a.md", [], 3)

    await queue.enqueue_sync("a.md", SyncReason.CONTENT_CHANGED)
    entry = await queue.claim_next_pending()
    with pytest.raises(in_work.ClaimLost):
        await in_work.run_while_held(await queue._redis(), entry, _index)

    assert written == ["s0"]
    drop.assert_not_called()


async def test_a_thread_that_splits_a_chunk_writes_no_further_piece_once_the_claim_is_lost(queue) -> None:
    written, first_written, given_up, ended = [], threading.Event(), threading.Event(), threading.Event()
    indexer = DocIndexerService.__new__(DocIndexerService)
    indexer._embed_progress = MagicMock()

    def _embed(content: str) -> list:
        if len(content) > 4:
            raise ValueError("input too long")
        return [0.0]

    def _upsert(ids: list, **_) -> None:
        written.extend(ids)
        first_written.set()
        given_up.wait(5)

    indexer._embed_model = MagicMock(get_text_embedding=_embed)
    indexer._collection = MagicMock(upsert=_upsert)

    def _split() -> None:
        try:
            indexer._split_and_embed("abcdefgh", "c1", {}, "a.md")
        finally:
            ended.set()

    async def _index() -> None:
        await asyncio.to_thread(_split)

    await queue.enqueue_sync("a.md", SyncReason.CONTENT_CHANGED)
    entry = await queue.claim_next_pending()
    redis = await queue._redis()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(in_work, "LEASE_S", 0.03)
        running = asyncio.create_task(in_work.run_while_held(redis, entry, _index))
        assert await asyncio.to_thread(first_written.wait, 5)
        await redis.hset(sync_entry_key(entry.id), "claim", "another-worker")
        with pytest.raises(in_work.ClaimLost):
            await asyncio.wait_for(running, timeout=5)
    given_up.set()
    assert await asyncio.to_thread(ended.wait, 5)

    assert written == ["c1_L0"]
