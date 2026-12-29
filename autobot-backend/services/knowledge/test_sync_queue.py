# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for the document sync queue (#4453).

Uses fakeredis so we can exercise the full state machine (enqueue → process → mark
done/failed, priority ordering, retry cap), transactions included, without a Redis server.
"""

from __future__ import annotations

import asyncio
import time
from typing import Awaitable, Callable, List
from unittest.mock import patch

import pytest
from fakeredis.aioredis import FakeRedis
from redis.asyncio.client import Pipeline

from services.knowledge.sync_queue import (
    MAX_ATTEMPTS,
    DocumentGone,
    DocumentSyncQueue,
    SyncQueueEntry,
    SyncQueueWorker,
    SyncReason,
    SyncStatus,
)


@pytest.fixture
def fake_redis() -> FakeRedis:
    return FakeRedis()


@pytest.fixture
def queue(fake_redis: FakeRedis) -> DocumentSyncQueue:
    """A :class:`DocumentSyncQueue` patched to return the in-memory fake."""

    async def _return_redis(database: str = "main"):
        return fake_redis

    q = DocumentSyncQueue()
    patcher = patch.object(q, "_redis", _return_redis)
    patcher.start()
    yield q
    patcher.stop()


# ---------------------------------------------------------------------------
# Enqueue / dequeue
# ---------------------------------------------------------------------------


class TestEnqueueDequeue:
    @pytest.mark.asyncio
    async def test_enqueue_returns_pending_entry(self, queue: DocumentSyncQueue) -> None:
        entry = await queue.enqueue_sync("docs/a.md", SyncReason.CONTENT_CHANGED)

        assert entry.document_path == "docs/a.md"
        assert entry.reason == SyncReason.CONTENT_CHANGED
        assert entry.status == SyncStatus.PENDING
        assert entry.attempts == 0

    @pytest.mark.asyncio
    async def test_get_next_pending_returns_enqueued_entry(self, queue: DocumentSyncQueue) -> None:
        enq = await queue.enqueue_sync("docs/a.md", SyncReason.MANUAL)

        nxt = await queue.get_next_pending()

        assert nxt is not None
        assert nxt.id == enq.id
        assert nxt.document_path == "docs/a.md"

    @pytest.mark.asyncio
    async def test_empty_queue_returns_none(self, queue: DocumentSyncQueue) -> None:
        assert await queue.get_next_pending() is None


# ---------------------------------------------------------------------------
# Priority ordering
# ---------------------------------------------------------------------------


class TestPriorityOrdering:
    @pytest.mark.asyncio
    async def test_content_changed_dequeued_before_manual(self, queue: DocumentSyncQueue) -> None:
        # Enqueue manual FIRST so FIFO would return it without priority.
        await queue.enqueue_sync("manual.md", SyncReason.MANUAL)
        # Small await gap so monotonic-suffix does not order them backwards.
        await asyncio.sleep(0)
        changed = await queue.enqueue_sync("changed.md", SyncReason.CONTENT_CHANGED)

        nxt = await queue.get_next_pending()

        assert nxt is not None
        assert nxt.id == changed.id
        assert nxt.reason == SyncReason.CONTENT_CHANGED

    @pytest.mark.asyncio
    async def test_priority_beats_fifo_across_one_second_gap(
        self, queue: DocumentSyncQueue, fake_redis: FakeRedis
    ) -> None:
        """Regression for #5078: FIFO component must not overflow priority bucket.

        With the old ``float(priority) + time.time() * 1e-9`` formula the
        FIFO component was ~1.76 today — larger than the priority gap of 1
        — so a MANUAL entry enqueued first would incorrectly come out ahead
        of a later CONTENT_CHANGED entry.  Simulate the 1-second enqueue
        gap by back-dating MANUAL's score in the fake zset and verify
        CONTENT_CHANGED still wins.
        """
        manual = await queue.enqueue_sync("manual.md", SyncReason.MANUAL)
        changed = await queue.enqueue_sync("changed.md", SyncReason.CONTENT_CHANGED)

        # MANUAL was enqueued 1 second earlier than CONTENT_CHANGED.
        now = time.time()
        scores = {manual.id: 2.0 * 1e12 + (now - 1.0), changed.id: 0.0 * 1e12 + now}
        await fake_redis.zadd("doc_sync:queue:pending", scores)

        nxt = await queue.get_next_pending()

        assert nxt is not None
        assert nxt.id == changed.id
        assert nxt.reason == SyncReason.CONTENT_CHANGED

    @pytest.mark.asyncio
    async def test_model_updated_between_content_and_manual(self, queue: DocumentSyncQueue) -> None:
        manual = await queue.enqueue_sync("m.md", SyncReason.MANUAL)
        await asyncio.sleep(0)
        model = await queue.enqueue_sync("mdl.md", SyncReason.MODEL_UPDATED)
        await asyncio.sleep(0)
        content = await queue.enqueue_sync("c.md", SyncReason.CONTENT_CHANGED)

        # Drain in priority order.
        first = await queue.get_next_pending()
        assert first.id == content.id
        await queue.mark_done(first.id)

        second = await queue.get_next_pending()
        assert second.id == model.id
        await queue.mark_done(second.id)

        third = await queue.get_next_pending()
        assert third.id == manual.id


# ---------------------------------------------------------------------------
# Atomic claim (#5079)
# ---------------------------------------------------------------------------


class TestAtomicClaim:
    @pytest.mark.asyncio
    async def test_claim_next_pending_returns_and_removes(self, queue: DocumentSyncQueue) -> None:
        entry = await queue.enqueue_sync("a.md", SyncReason.MANUAL)

        claimed = await queue.claim_next_pending()

        assert claimed is not None
        assert claimed.id == entry.id
        assert claimed.status == SyncStatus.PROCESSING
        # Queue is now empty — no second claim possible.
        assert await queue.claim_next_pending() is None

    @pytest.mark.asyncio
    async def test_claim_next_pending_empty_queue_returns_none(self, queue: DocumentSyncQueue) -> None:
        assert await queue.claim_next_pending() is None

    @pytest.mark.asyncio
    async def test_concurrent_claims_only_one_wins(self, queue: DocumentSyncQueue) -> None:
        """Two workers calling claim_next_pending concurrently — exactly one gets it."""
        await queue.enqueue_sync("a.md", SyncReason.CONTENT_CHANGED)

        results = await asyncio.gather(
            queue.claim_next_pending(),
            queue.claim_next_pending(),
        )

        # Exactly one result is non-None; the other is None.
        winners = [r for r in results if r is not None]
        assert len(winners) == 1
        assert winners[0].status == SyncStatus.PROCESSING


# ---------------------------------------------------------------------------
# Path deduplication (#5080)
# ---------------------------------------------------------------------------


class TestPathDedup:
    @pytest.mark.asyncio
    async def test_duplicate_enqueue_returns_existing_entry(self, queue: DocumentSyncQueue) -> None:
        first = await queue.enqueue_sync("docs/a.md", SyncReason.CONTENT_CHANGED)
        second = await queue.enqueue_sync("docs/a.md", SyncReason.MANUAL)

        # Same entry returned — not a new one.
        assert second.id == first.id
        # Only one pending entry in the queue.
        stats = await queue.stats()
        assert stats["pending"] == 1

    @pytest.mark.asyncio
    async def test_reenqueue_allowed_after_mark_done(self, queue: DocumentSyncQueue) -> None:
        first = await queue.enqueue_sync("docs/a.md", SyncReason.CONTENT_CHANGED)
        await queue.mark_processing(first.id)
        await queue.mark_done(first.id)

        # Path is free again — a fresh enqueue creates a new entry.
        second = await queue.enqueue_sync("docs/a.md", SyncReason.CONTENT_CHANGED)

        assert second.id != first.id
        stats = await queue.stats()
        assert stats["pending"] == 1
        assert stats["done"] == 1

    @pytest.mark.asyncio
    async def test_reenqueue_allowed_after_terminal_failure(self, queue: DocumentSyncQueue) -> None:
        first = await queue.enqueue_sync("docs/a.md", SyncReason.CONTENT_CHANGED)
        for _ in range(MAX_ATTEMPTS):
            await queue.mark_processing(first.id)
            await queue.mark_failed(first.id, "boom")

        # Terminal failure frees the dedup key.
        second = await queue.enqueue_sync("docs/a.md", SyncReason.CONTENT_CHANGED)
        assert second.id != first.id


class TestEditedWhileInWork:
    """#21781: a document that changes while it is indexed is indexed once more, with its newest content."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("end", ["done", "failed"])
    async def test_it_is_queued_again_when_the_work_ends(self, queue: DocumentSyncQueue, end: str) -> None:
        first = await queue.enqueue_sync("a.md", SyncReason.MANUAL)
        for _ in range(MAX_ATTEMPTS if end == "failed" else 1):
            assert (await queue.claim_next_pending()).id == first.id
            same = [await queue.enqueue_sync("a.md", SyncReason.CONTENT_CHANGED) for _ in range(2)]
            assert [entry.id for entry in same] == [first.id] * 2
            await (queue.mark_failed(first.id, "boom") if end == "failed" else queue.mark_done(first.id))

        again = await queue.claim_next_pending()
        assert again is not None and again.id != first.id and again.document_path == "a.md"
        await queue.mark_done(again.id)
        assert (await queue.stats())["pending"] == 0, "two edits need one more run, not two"

    @pytest.mark.asyncio
    async def test_an_edit_before_the_work_begins_needs_no_second_run(self, queue: DocumentSyncQueue) -> None:
        first = await queue.enqueue_sync("a.md", SyncReason.MANUAL)
        await queue.enqueue_sync("a.md", SyncReason.CONTENT_CHANGED)
        await queue.claim_next_pending()
        await queue.mark_done(first.id)
        assert (await queue.stats())["pending"] == 0

    @pytest.mark.asyncio
    @pytest.mark.parametrize("end", ["done", "failed"])
    @pytest.mark.parametrize("read", ["get", "hgetall"])
    async def test_work_that_ends_during_the_request_loses_no_edit(
        self, queue: DocumentSyncQueue, monkeypatch, end: str, read: str
    ) -> None:
        """The end comes after the request read the path (``get``), or the entry in work (``hgetall``)."""
        first = await queue.enqueue_sync("a.md", SyncReason.MANUAL)
        await queue.claim_next_pending()
        for _ in range(MAX_ATTEMPTS - 1 if end == "failed" else 0):
            await queue.mark_failed(first.id, "boom")
            await queue.claim_next_pending()

        async def _finish() -> None:
            await (queue.mark_failed(first.id, "boom") if end == "failed" else queue.mark_done(first.id))

        _once_after(monkeypatch, read, _finish)
        again = await queue.enqueue_sync("a.md", SyncReason.CONTENT_CHANGED)
        assert again.id != first.id and again.status == SyncStatus.PENDING
        assert (await queue.stats())["pending"] == 1

    @pytest.mark.asyncio
    async def test_an_edit_during_the_end_of_the_work_is_not_lost(self, queue: DocumentSyncQueue, monkeypatch) -> None:
        """The end has looked for a note and found none; the edit leaves one before the end is written."""
        first = await queue.enqueue_sync("a.md", SyncReason.MANUAL)
        await queue.claim_next_pending()

        async def _edit() -> None:
            assert (await queue.enqueue_sync("a.md", SyncReason.CONTENT_CHANGED)).id == first.id

        _once_after(monkeypatch, "exists", _edit)
        await queue.mark_done(first.id)
        again = await queue.claim_next_pending()
        assert again is not None and again.id != first.id and again.document_path == "a.md"

    @pytest.mark.asyncio
    async def test_requests_at_the_same_moment_share_one_entry(self, queue: DocumentSyncQueue, monkeypatch) -> None:
        """Another request queues the document after this one saw that it has no entry."""
        other: List[SyncQueueEntry] = []

        async def _enqueue() -> None:
            other.append(await queue.enqueue_sync("a.md", SyncReason.CONTENT_CHANGED))

        _once_after(monkeypatch, "get", _enqueue)
        mine = await queue.enqueue_sync("a.md", SyncReason.MANUAL)
        assert [entry.id for entry in other] == [mine.id]
        assert (await queue.stats())["pending"] == 1


def _once_after(monkeypatch, command: str, act: Callable[[], Awaitable[None]]) -> None:
    """Let *act* happen right after the next *command* of a transaction, before the transaction ends."""
    real, waiting = getattr(Pipeline, command), [act]

    async def _then_act(pipe, *args, **kwargs):
        answer = await real(pipe, *args, **kwargs)
        if waiting:
            await waiting.pop()()
        return answer

    monkeypatch.setattr(Pipeline, command, _then_act)


# ---------------------------------------------------------------------------
# State transitions
# ---------------------------------------------------------------------------


class TestStateTransitions:
    @pytest.mark.asyncio
    async def test_mark_processing_removes_from_pending(self, queue: DocumentSyncQueue) -> None:
        entry = await queue.enqueue_sync("a.md", SyncReason.MANUAL)

        await queue.mark_processing(entry.id)

        assert await queue.get_next_pending() is None
        pending = await queue.list_entries(SyncStatus.PENDING)
        assert pending == []

    @pytest.mark.asyncio
    async def test_mark_done_moves_to_done_collection(self, queue: DocumentSyncQueue) -> None:
        entry = await queue.enqueue_sync("a.md", SyncReason.MANUAL)
        await queue.mark_processing(entry.id)

        await queue.mark_done(entry.id)

        stats = await queue.stats()
        assert stats["done"] == 1
        assert stats["pending"] == 0
        assert stats["failed"] == 0


# ---------------------------------------------------------------------------
# Retry / failure semantics
# ---------------------------------------------------------------------------


class TestFailureAndRetry:
    @pytest.mark.asyncio
    async def test_failed_under_limit_requeues(self, queue: DocumentSyncQueue) -> None:
        entry = await queue.enqueue_sync("a.md", SyncReason.CONTENT_CHANGED)
        await queue.mark_processing(entry.id)

        updated = await queue.mark_failed(entry.id, "transient embedding error")

        assert updated.status == SyncStatus.PENDING
        assert updated.attempts == 1
        assert updated.last_error == "transient embedding error"
        # The entry should be back on the pending queue for retry.
        nxt = await queue.get_next_pending()
        assert nxt is not None and nxt.id == entry.id

    @pytest.mark.asyncio
    async def test_mark_failed_three_times_terminates_as_failed(self, queue: DocumentSyncQueue) -> None:
        entry = await queue.enqueue_sync("a.md", SyncReason.CONTENT_CHANGED)

        for attempt in range(MAX_ATTEMPTS):
            await queue.mark_processing(entry.id)
            updated = await queue.mark_failed(entry.id, f"attempt {attempt} failed")

        assert updated.status == SyncStatus.FAILED
        assert updated.attempts == MAX_ATTEMPTS
        assert updated.last_error == f"attempt {MAX_ATTEMPTS - 1} failed"
        stats = await queue.stats()
        assert stats["failed"] == 1
        assert stats["pending"] == 0

    @pytest.mark.asyncio
    async def test_failed_entries_appear_in_list_entries(self, queue: DocumentSyncQueue) -> None:
        entry = await queue.enqueue_sync("a.md", SyncReason.CONTENT_CHANGED)
        for _ in range(MAX_ATTEMPTS):
            await queue.mark_processing(entry.id)
            await queue.mark_failed(entry.id, "boom")

        failed = await queue.list_entries(SyncStatus.FAILED)

        assert len(failed) == 1
        assert failed[0].id == entry.id
        assert failed[0].status == SyncStatus.FAILED


# ---------------------------------------------------------------------------
# Worker loop via process_one()
# ---------------------------------------------------------------------------


class TestWorkerLoop:
    @pytest.mark.asyncio
    async def test_process_one_runs_processor_and_marks_done(self, queue: DocumentSyncQueue) -> None:
        entry = await queue.enqueue_sync("a.md", SyncReason.MANUAL)
        called: List[str] = []

        async def processor(e: SyncQueueEntry) -> None:
            called.append(e.id)

        processed = await queue.process_one(processor)

        assert processed is not None
        assert processed.id == entry.id
        assert called == [entry.id]
        stats = await queue.stats()
        assert stats["done"] == 1
        assert stats["pending"] == 0

    @pytest.mark.asyncio
    async def test_process_one_records_failure_and_requeues(self, queue: DocumentSyncQueue) -> None:
        await queue.enqueue_sync("a.md", SyncReason.CONTENT_CHANGED)

        async def processor(_: SyncQueueEntry) -> None:
            raise RuntimeError("embedding model offline")

        result = await queue.process_one(processor)

        assert result is not None
        assert result.status == SyncStatus.PENDING  # retry
        assert result.attempts == 1
        assert "embedding model offline" in (result.last_error or "")
        stats = await queue.stats()
        assert stats["pending"] == 1

    @pytest.mark.asyncio
    async def test_process_one_empty_queue_returns_none(self, queue: DocumentSyncQueue) -> None:
        async def processor(_: SyncQueueEntry) -> None:
            pytest.fail("processor must not run on empty queue")

        assert await queue.process_one(processor) is None

    @pytest.mark.asyncio
    async def test_sync_queue_worker_drains_pending(self, queue: DocumentSyncQueue) -> None:
        """SyncQueueWorker.run() processes pending entries and idles otherwise."""
        processed_ids: List[str] = []

        async def processor(e: SyncQueueEntry) -> None:
            processed_ids.append(e.id)

        entry = await queue.enqueue_sync("a.md", SyncReason.MANUAL)
        worker = SyncQueueWorker(queue=queue, idle_sleep_seconds=0.01, processor=processor)
        task = asyncio.create_task(worker.run())

        # Let the worker pick up the entry.
        for _ in range(50):
            await asyncio.sleep(0.01)
            if processed_ids:
                break

        worker.stop()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

        assert processed_ids == [entry.id]


# ---------------------------------------------------------------------------
# Pruning
# ---------------------------------------------------------------------------


class TestPrune:
    @pytest.mark.asyncio
    async def test_prune_done_removes_expired_entries(self, queue: DocumentSyncQueue, fake_redis: FakeRedis) -> None:
        entry = await queue.enqueue_sync("a.md", SyncReason.MANUAL)
        await queue.mark_processing(entry.id)
        await queue.mark_done(entry.id)

        # Back-date the done-zset score so the entry is "old".
        await fake_redis.zadd("doc_sync:queue:done", {entry.id: 0.0})

        pruned = await queue.prune_done(older_than_seconds=3600)

        assert pruned == 1
        stats = await queue.stats()
        assert stats["done"] == 0


# ---------------------------------------------------------------------------
# Admin endpoint integration (smoke test without FastAPI)
# ---------------------------------------------------------------------------


class TestAdminEndpoint:
    @pytest.mark.asyncio
    async def test_admin_endpoint_returns_pending_and_failed(self, queue: DocumentSyncQueue) -> None:
        from api.knowledge_sync_queue import get_sync_queue

        pending_entry = await queue.enqueue_sync("a.md", SyncReason.CONTENT_CHANGED)
        failed_entry = await queue.enqueue_sync("b.md", SyncReason.MANUAL)
        for _ in range(MAX_ATTEMPTS):
            await queue.mark_processing(failed_entry.id)
            await queue.mark_failed(failed_entry.id, "nope")

        with patch("api.knowledge_sync_queue.get_document_sync_queue", return_value=queue):
            response = await get_sync_queue(limit=10, offset=0, admin_check=True)

        pending_ids = {e["id"] for e in response["pending"]}
        failed_ids = {e["id"] for e in response["failed"]}
        assert pending_entry.id in pending_ids
        assert failed_entry.id in failed_ids
        assert response["counts"]["pending"] == 1
        assert response["counts"]["failed"] == 1


class TestVanishedFile20968:
    """A file that no longer exists is dropped once as gone; a real error still retries (#20968)."""

    @pytest.mark.asyncio
    async def test_a_vanished_file_is_gone_after_one_attempt_not_failed(self, queue: DocumentSyncQueue, caplog) -> None:
        await queue.enqueue_sync("docs/adr/.~tmp~/template.md", SyncReason.CONTENT_CHANGED)

        async def processor(entry: SyncQueueEntry) -> None:
            raise DocumentGone("file vanished")  # message deliberately omits the path

        with caplog.at_level("INFO"):
            result = await queue.process_one(processor)

        assert result is not None and result.status == SyncStatus.GONE and result.attempts == 0
        stats = await queue.stats()
        assert stats["failed"] == 0 and stats["pending"] == 0
        assert "dropped" in caplog.text
        assert "docs/adr/.~tmp~/template.md" in caplog.text  # the path itself, so stale chunks can be found
        gone = await queue.list_entries(SyncStatus.GONE)
        assert [e.id for e in gone] == [result.id] and gone[0].status == SyncStatus.GONE
        again = await queue.enqueue_sync(result.document_path, SyncReason.CONTENT_CHANGED)
        assert again.id != result.id, "the dedup key was cleared"
        assert (await queue.stats())["pending"] == 1

    @pytest.mark.asyncio
    async def test_done_and_gone_are_paged_by_their_own_status(self, queue: DocumentSyncQueue) -> None:
        async def done(_: SyncQueueEntry) -> None:
            return None

        async def vanished(_: SyncQueueEntry) -> None:
            raise DocumentGone("gone")

        for i, processor in enumerate([done, vanished, done, vanished, done]):
            await queue.enqueue_sync(f"p{i}.md", SyncReason.CONTENT_CHANGED)
            await queue.process_one(processor)
        gone = await queue.list_entries(SyncStatus.GONE, limit=10)
        finished = await queue.list_entries(SyncStatus.DONE, limit=10)
        assert sorted(e.document_path for e in gone) == ["p1.md", "p3.md"]
        assert sorted(e.document_path for e in finished) == ["p0.md", "p2.md", "p4.md"]
        page = await queue.list_entries(SyncStatus.DONE, limit=2, offset=1)
        assert len(page) == 2 and all(e.status == SyncStatus.DONE for e in page)
        tail = await queue.list_entries(SyncStatus.DONE, limit=2, offset=2)
        assert len(tail) == 1

    @pytest.mark.asyncio
    async def test_an_inaccessible_path_is_retried_not_gone(self, tmp_path, monkeypatch) -> None:
        from pathlib import Path

        from services.knowledge.sync_queue import _raise_if_gone

        present = tmp_path / "here.md"
        await asyncio.to_thread(present.write_text, "x", encoding="utf-8")
        await _raise_if_gone(present)  # exists: no error

        def denied(_self):
            raise PermissionError("mount unavailable")

        monkeypatch.setattr(Path, "stat", denied)
        with pytest.raises(PermissionError):
            await _raise_if_gone(present)

    @pytest.mark.asyncio
    async def test_the_reindex_processor_reports_a_missing_path_as_gone(self, tmp_path) -> None:
        from services.knowledge.sync_queue import _reindex_processor

        entry = SyncQueueEntry(id="e1", document_path=str(tmp_path / "missing.md"), reason=SyncReason.MANUAL)
        with pytest.raises(DocumentGone):
            await _reindex_processor(entry)

    @pytest.mark.asyncio
    async def test_a_genuine_error_still_retries_to_max_attempts(self, queue: DocumentSyncQueue) -> None:
        await queue.enqueue_sync("a.md", SyncReason.CONTENT_CHANGED)

        async def processor(_: SyncQueueEntry) -> None:
            raise RuntimeError("File not found: transient mount")

        last = None
        for _ in range(MAX_ATTEMPTS):
            last = await queue.process_one(processor)
        assert last is not None and last.status == SyncStatus.FAILED and last.attempts == MAX_ATTEMPTS
