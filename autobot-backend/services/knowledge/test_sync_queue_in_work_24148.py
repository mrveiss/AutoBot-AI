# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24148: a document whose indexing was cut off comes back to the queue, and only that one."""

from __future__ import annotations

import asyncio
import time

import pytest
from fakeredis.aioredis import FakeRedis
from redis.asyncio.client import Pipeline

from autobot_shared.eventually import eventually
from services.knowledge import sync_queue_in_work as in_work
from services.knowledge.sync_queue import (
    MAX_ATTEMPTS,
    DocumentSyncQueue,
    SyncQueueEntry,
    SyncQueueWorker,
    SyncReason,
    SyncStatus,
)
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


async def _indexed(_: SyncQueueEntry) -> None:
    return None


async def _counts(queue: DocumentSyncQueue) -> tuple[int, int, int, int]:
    counts = await queue.stats()
    return counts["pending"], counts["processing"], counts["failed"], counts["done"]


async def _taken(queue: DocumentSyncQueue, path: str = "a.md") -> SyncQueueEntry:
    await queue.enqueue_sync(path, SyncReason.CONTENT_CHANGED)
    entry = await queue.claim_next_pending()
    assert entry is not None
    return entry


async def _worker_ends(redis: FakeRedis, entry: SyncQueueEntry) -> None:
    """The process ends: nobody moves the entry's time on, and it passes."""
    await redis.zadd(in_work.IN_WORK_KEY, {entry.id: time.time() - 1})


async def test_a_stopped_worker_hands_its_entry_back_and_no_attempt_is_counted(queue) -> None:
    first = await queue.enqueue_sync("a.md", SyncReason.CONTENT_CHANGED)
    begun = asyncio.Event()

    async def _never_ends(_: SyncQueueEntry) -> None:
        begun.set()
        await asyncio.Event().wait()

    work = asyncio.create_task(queue.process_one(_never_ends))
    await begun.wait()
    assert await _counts(queue) == (0, 1, 0, 0), "the counts show the entry in work"
    work.cancel()
    with pytest.raises(asyncio.CancelledError):
        await work

    again = await queue.process_one(_indexed)
    assert again is not None and (again.id, again.attempts, again.status) == (first.id, 0, SyncStatus.DONE)
    assert await _counts(queue) == (0, 0, 0, 1)


async def test_the_entry_of_a_worker_that_ended_is_processed_and_blocks_no_later_change(queue, redis) -> None:
    lost = await _taken(queue)
    assert await queue.return_abandoned() == 0, "its time has not passed"
    await _worker_ends(redis, lost)

    assert await queue.return_abandoned() == 1
    done = await queue.process_one(_indexed)
    assert done is not None and (done.id, done.attempts, done.status) == (lost.id, 1, SyncStatus.DONE)
    assert (await queue.enqueue_sync("a.md", SyncReason.CONTENT_CHANGED)).id != lost.id


async def test_the_start_finds_an_entry_taken_before_its_worker_was_recorded(queue, redis) -> None:
    """As earlier versions left them: status ``processing``, and no list that names the entry."""
    lost = await _taken(queue)
    await redis.zrem(in_work.IN_WORK_KEY, lost.id)
    await redis.hdel(sync_entry_key(lost.id), "claim")
    assert await queue.return_abandoned() == 0
    seen: list[str] = []

    async def _index(entry: SyncQueueEntry) -> None:
        seen.append(entry.id)

    worker = asyncio.create_task(SyncQueueWorker(queue, idle_sleep_seconds=0.01, processor=_index).run())
    await eventually(lambda: seen, watch=worker)
    worker.cancel()
    await asyncio.gather(worker, return_exceptions=True)
    assert seen == [lost.id]


async def test_an_entry_that_is_worked_on_stays_with_its_worker(queue, monkeypatch) -> None:
    """Its first span is over already, so only the renewal keeps the entry from a second worker."""
    asked: list[float] = []

    def _until() -> float:
        asked.append(time.time() + (1000 if asked else -1))
        return asked[-1]

    monkeypatch.setattr(in_work, "LEASE_S", 0.03)
    monkeypatch.setattr(in_work, "lease_end", _until)
    await queue.enqueue_sync("a.md", SyncReason.CONTENT_CHANGED)
    finish = asyncio.Event()
    work = asyncio.create_task(queue.process_one(lambda _: finish.wait()))
    await eventually(lambda: len(asked) >= 3, watch=work)  # the second renewal begins when the first is stored

    assert await queue.return_abandoned(every_entry=True) == 0
    assert await queue.claim_next_pending() is None
    finish.set()
    done = await work
    assert done is not None and done.status == SyncStatus.DONE


async def test_the_result_of_a_worker_that_lost_the_entry_is_not_recorded(queue, redis) -> None:
    slow = await _taken(queue)
    await _worker_ends(redis, slow)
    await queue.return_abandoned()
    second = await queue.claim_next_pending()
    assert second is not None and second.id == slow.id and second.claim != slow.claim

    await queue.mark_done(slow.id, claim=slow.claim)
    await queue.mark_failed(slow.id, "late", slow.claim)
    assert await _counts(queue) == (0, 1, 0, 0), "the second worker still has it"
    await queue.mark_done(second.id, claim=second.claim)
    assert await _counts(queue) == (0, 0, 0, 1)


async def test_an_entry_that_changes_after_the_look_is_left_alone(queue, redis) -> None:
    """Both were due when the IDs were read; one ended since then, the other's worker moved its time on."""
    ended, extended = await _taken(queue), await _taken(queue, "b.md")
    for entry in (ended, extended):
        await _worker_ends(redis, entry)
    due = await in_work.to_judge(redis)
    await queue.mark_done(ended.id, claim=ended.claim)
    assert await in_work.extend(redis, extended)

    assert sorted(due) == sorted([ended.id, extended.id])
    assert [await in_work.take_over(redis, i) for i in due] == [None, None]
    assert await _counts(queue) == (0, 1, 0, 1)


async def test_a_worker_that_lost_the_entry_does_not_move_its_time_on(queue, redis) -> None:
    slow = await _taken(queue)
    await _worker_ends(redis, slow)
    await queue.return_abandoned()
    second = await queue.claim_next_pending()
    assert second is not None
    await _worker_ends(redis, second)

    assert not await in_work.extend(redis, slow)
    assert await queue.return_abandoned() == 1, "the second worker is gone as well"


async def test_a_read_that_fails_at_the_claim_leaves_the_entry_in_the_queue(queue, monkeypatch) -> None:
    waiting = await queue.enqueue_sync("a.md", SyncReason.CONTENT_CHANGED)

    async def _fails(*_, **__):
        raise ConnectionError("gone")

    with monkeypatch.context() as patch:
        patch.setattr(Pipeline, "hgetall", _fails)
        with pytest.raises(ConnectionError):
            await queue.claim_next_pending()
    assert await _counts(queue) == (1, 0, 0, 0)
    claimed = await queue.claim_next_pending()
    assert claimed is not None and claimed.id == waiting.id


async def test_the_start_puts_a_waiting_entry_back_that_the_queue_lost(queue, redis) -> None:
    """As an earlier version left it when the read after the claim failed: ``pending``, and in no list."""
    lost = await queue.enqueue_sync("a.md", SyncReason.CONTENT_CHANGED)
    await redis.zrem(in_work.PENDING_KEY, lost.id)

    await queue.return_abandoned(every_entry=True)
    found = await queue.claim_next_pending()
    assert found is not None and (found.id, found.attempts) == (lost.id, 0)


async def test_an_entry_that_cannot_be_read_counts_as_failed_and_holds_up_no_other(queue, redis) -> None:
    broken, lapsed = await queue.enqueue_sync("a.md", SyncReason.CONTENT_CHANGED), "lapsed"
    await redis.hset(sync_entry_key(broken.id), "reason", "unknown")
    await redis.hset(sync_entry_key(lapsed), mapping={"id": lapsed, "status": "processing", "attempts": "many"})
    await redis.zadd(in_work.IN_WORK_KEY, {lapsed: time.time() - 1})
    good = await queue.enqueue_sync("b.md", SyncReason.CONTENT_CHANGED)

    assert await queue.return_abandoned(every_entry=True) == 0
    done = await queue.process_one(_indexed)
    assert done is not None and done.id == good.id
    assert await _counts(queue) == (0, 0, 2, 1)
    assert await queue.list_entries(SyncStatus.FAILED) == []
    assert (await queue.enqueue_sync("a.md", SyncReason.CONTENT_CHANGED)).id != broken.id


async def test_an_entry_at_the_head_that_cannot_be_read_does_not_stop_the_claims(queue, redis) -> None:
    broken = await queue.enqueue_sync("a.md", SyncReason.CONTENT_CHANGED)
    await redis.hset(sync_entry_key(broken.id), "status", "unknown")
    good = await queue.enqueue_sync("b.md", SyncReason.CONTENT_CHANGED)

    assert await queue.claim_next_pending() is None
    assert await _counts(queue) == (1, 0, 1, 0)
    claimed = await queue.claim_next_pending()
    assert claimed is not None and claimed.id == good.id


async def test_a_worker_that_gives_a_sign_of_life_at_the_last_moment_keeps_its_entry(queue, redis, monkeypatch) -> None:
    """Its time is read as over; it is moved on before the entry can be taken over."""
    entry = await _taken(queue)
    await _worker_ends(redis, entry)
    real, waiting = Pipeline.zscore, [entry]

    async def _then_extend(pipe, *args, **kwargs):
        until = await real(pipe, *args, **kwargs)
        if waiting:
            assert await in_work.extend(redis, waiting.pop())
        return until

    monkeypatch.setattr(Pipeline, "zscore", _then_extend)
    assert await in_work.take_over(redis, entry.id) is None
    assert not waiting and await in_work.is_held(redis, entry.id, entry.claim)


async def test_a_finished_entry_leaves_the_list_of_those_in_work(queue, redis) -> None:
    """A version without that list ends an entry and does not take it out."""
    entry = await _taken(queue)
    await queue.mark_done(entry.id, claim=entry.claim)
    await _worker_ends(redis, entry)
    assert await queue.return_abandoned() == 0
    assert await _counts(queue) == (0, 0, 0, 1)


async def test_a_look_that_fails_keeps_no_document_from_being_indexed_and_is_repeated(queue, monkeypatch) -> None:
    looks: list[bool] = []

    async def _fails_once(_, every_entry: bool = False) -> list[str]:
        looks.append(every_entry)
        if len(looks) == 1:
            raise ConnectionError("gone")
        return []

    monkeypatch.setattr(in_work, "LEASE_S", 0.03)
    monkeypatch.setattr(in_work, "to_judge", _fails_once)
    waiting = await queue.enqueue_sync("a.md", SyncReason.CONTENT_CHANGED)
    seen: list[tuple[str, int]] = []

    async def _index(entry: SyncQueueEntry) -> None:
        seen.append((entry.id, len(looks)))

    worker = asyncio.create_task(SyncQueueWorker(queue, idle_sleep_seconds=0.01, processor=_index).run())
    await eventually(lambda: len(looks) >= 3, watch=worker)
    worker.cancel()
    await asyncio.gather(worker, return_exceptions=True)
    assert seen == [(waiting.id, 1)]
    assert looks[:3] == [True, True, False], "every entry is looked at until that went through once"


async def test_a_document_that_ends_the_process_each_time_is_parked(queue, redis) -> None:
    await queue.enqueue_sync("a.md", SyncReason.CONTENT_CHANGED)
    for _ in range(MAX_ATTEMPTS):
        entry = await queue.claim_next_pending()
        assert entry is not None
        await _worker_ends(redis, entry)
        await queue.return_abandoned()

    assert await _counts(queue) == (0, 0, 1, 0)
    parked = (await queue.list_entries(SyncStatus.FAILED))[0]
    assert parked.attempts == MAX_ATTEMPTS and "the worker ended" in (parked.last_error or "")
    assert "claim" not in parked.to_dict()
