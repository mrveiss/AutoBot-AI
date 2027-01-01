# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Persistent document sync queue for reliable re-indexing (#4453).

Provides a Redis-backed work queue so document re-indexing survives worker
crashes and gains retry logic, priority ordering, and status tracking.

Design
------
These Redis keys back the queue (DB: ``main``):

* ``doc_sync:entry:{id}``      hash    – serialized :class:`SyncQueueEntry`
* ``doc_sync:queue:pending``   zset    – entry IDs ordered by priority score
* ``doc_sync:queue:in_work``   zset    – entry IDs a worker has taken, with the end of its time
  (``sync_queue_in_work``: an entry whose worker is gone comes back, #24148)
* ``doc_sync:queue:failed``    zset    – entry IDs of terminally-failed work
* ``doc_sync:queue:done``      zset    – entry IDs of completed work (TTL pruned)

Priority scores order pending work so that ``content_changed`` entries are
dequeued before ``model_updated`` which are dequeued before ``manual``.  FIFO
within a priority is preserved by appending a monotonic fractional component
to the score at enqueue time.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, List

from autobot_shared.logging_manager import get_logger
from autobot_shared.poll_loop_scheduler import honour_pending_cancellation
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.redis_utils import decode_redis_value
from autobot_shared.security.failure_description import describe_failure
from services.knowledge import sync_queue_in_work as in_work
from services.knowledge.sync_queue_entry import (
    DocumentGone,
    SyncQueueEntry,
    SyncReason,
    SyncStatus,
    queue_score,
    readable,
    sync_entry_key,
)
from services.knowledge.sync_queue_in_work import FAILED_KEY as _FAILED_KEY
from services.knowledge.sync_queue_in_work import IN_WORK_KEY as _IN_WORK_KEY
from services.knowledge.sync_queue_in_work import PENDING_KEY as _PENDING_KEY

logger = get_logger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_DONE_KEY = "doc_sync:queue:done"
_PENDING_PATH_KEY_PREFIX = "doc_sync:pending_paths:"
_AGAIN_KEY_PREFIX = "doc_sync:again:"
#: The note under that prefix when a late write asks for the run, not an edit: that run keeps the count of attempts.
_LATE_WRITE = "late-write"

MAX_ATTEMPTS = 3
DONE_TTL_SECONDS = 7 * 24 * 3600  # 7 days
#: How long a stopping worker tries to hand its entry back; after that, the end of its time does it.
_GIVE_BACK_TIMEOUT_S = 5


# ---------------------------------------------------------------------------
# DocumentSyncQueue
# ---------------------------------------------------------------------------


class DocumentSyncQueue:
    """Persistent priority-ordered queue of re-indexing work items.

    A thin wrapper over Redis — a single instance is safe to share across
    callers and across processes because all state lives in Redis.
    """

    def __init__(self, database: str = "main") -> None:
        self._database = database

    # ------------------------------------------------------------------
    # Redis helpers
    # ------------------------------------------------------------------

    async def _redis(self):
        return await get_async_redis_client(database=self._database)

    @staticmethod
    def _pending_path_key(path: str) -> str:
        return f"{_PENDING_PATH_KEY_PREFIX}{path}"

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def enqueue_sync(self, document_path: str, reason: SyncReason) -> SyncQueueEntry:
        """Create a pending entry for ``document_path`` and return it.

        Dedups by ``document_path``: if an entry for this path is already
        pending (or currently being processed), returns that entry instead
        of creating a duplicate.  The secondary key is cleared when the
        entry reaches a terminal state via :meth:`mark_done` or
        :meth:`mark_failed` (permanent failure only).  A document that is
        being processed is queued once more when that ends (#21781).
        """
        return await self._enqueue(SyncQueueEntry(str(uuid.uuid4()), document_path, reason))

    async def _enqueue(self, entry: SyncQueueEntry, late_write: bool = False) -> SyncQueueEntry:
        """:meth:`enqueue_sync` for a new *entry*. After a late write, the note of an edit that is there stays."""
        redis, document_path, reason = await self._redis(), entry.document_path, entry.reason
        path_key = self._pending_path_key(document_path)

        async def _step(pipe: Any) -> SyncQueueEntry:
            """Run again from the start when another request or the end of the work changed what it read."""
            held = await self._unfinished(pipe, path_key)
            if held is None:
                pipe.multi()
                self._put(pipe, entry)
                return entry
            if held.status == SyncStatus.PROCESSING:  # its newest content may not have been read
                pipe.multi()
                pipe.set(_AGAIN_KEY_PREFIX + document_path, _LATE_WRITE if late_write else held.id, nx=late_write)
            return held

        queued = await redis.transaction(_step, path_key, value_from_callable=True)
        if queued is entry:
            logger.info("enqueued sync: path=%s reason=%s id=%s", document_path, reason.value, entry.id)
        else:
            logger.debug("enqueue_sync dedup: path=%s already queued as id=%s", document_path, queued.id)
        return queued

    async def _unfinished(self, pipe: Any, path_key: str) -> SyncQueueEntry | None:
        """The entry that waits or is in work under *path_key*; None also for a stale key. Watches the entry."""
        held_id = await pipe.get(path_key)
        if held_id is None:
            return None
        held_key = sync_entry_key(decode_redis_value(held_id))
        await pipe.watch(held_key)
        held = readable(await pipe.hgetall(held_key), decode_redis_value(held_id))
        return held if held and held.status in (SyncStatus.PENDING, SyncStatus.PROCESSING) else None

    def _put(self, pipe: Any, entry: SyncQueueEntry) -> None:
        pipe.hset(sync_entry_key(entry.id), mapping=entry.to_redis_mapping())
        pipe.zadd(_PENDING_KEY, {entry.id: queue_score(entry.reason)})
        pipe.set(self._pending_path_key(entry.document_path), entry.id)

    async def _end(self, entry: SyncQueueEntry, collection: str, claim: str | None) -> bool:
        """Give an entry its final state. In the same step, free its path (#5080), or queue the document once more
        if it was edited while it was in work (#21781), or a late write fell on it and it was not parked (#24247).
        Under a *claim* that is no longer in force, nothing changes."""
        redis, note, path = await self._redis(), _AGAIN_KEY_PREFIX + entry.document_path, entry.document_path
        entry_id, entry.claim = entry.id, ""

        async def _step(pipe: Any) -> bool:
            if not await in_work.is_held(pipe, entry_id, claim):
                return False
            noted = await pipe.get(note)
            late = noted is not None and decode_redis_value(noted) == _LATE_WRITE
            pipe.multi()
            pipe.hset(sync_entry_key(entry_id), mapping=entry.to_redis_mapping())
            pipe.zrem(_PENDING_KEY, entry_id)
            pipe.zrem(_IN_WORK_KEY, entry_id)
            pipe.zadd(collection, {entry_id: time.time()})
            pipe.delete(note, self._pending_path_key(path))
            if noted is not None and not (late and entry.status == SyncStatus.FAILED):
                again = SyncQueueEntry(str(uuid.uuid4()), path, SyncReason.CONTENT_CHANGED)
                again.attempts = entry.attempts if late else 0
                self._put(pipe, again)
            return True

        return _recorded(
            await redis.transaction(_step, note, sync_entry_key(entry_id), value_from_callable=True), entry
        )

    async def _to_pending(self, entry: SyncQueueEntry, claim: str | None) -> bool:
        """Put an entry that was in work back into the queue, unless *claim* is no longer in force."""
        entry.status, entry.claim = SyncStatus.PENDING, ""

        async def _step(pipe: Any) -> bool:
            if not await in_work.is_held(pipe, entry.id, claim):
                return False
            pipe.multi()
            pipe.hset(sync_entry_key(entry.id), mapping=entry.to_redis_mapping())
            pipe.zadd(_PENDING_KEY, {entry.id: queue_score(entry.reason)})
            pipe.zrem(_IN_WORK_KEY, entry.id)
            return True

        redis = await self._redis()
        return _recorded(await redis.transaction(_step, sync_entry_key(entry.id), value_from_callable=True), entry)

    async def get_next_pending(self) -> SyncQueueEntry | None:
        """Return the highest-priority pending entry without dequeuing it.

        Uses ``zrange`` with ``withscores=False`` to read the smallest-score
        member (priority 0 before 1 before 2, FIFO inside a bucket).

        Note: this is an inspection helper.  Workers must use
        :meth:`claim_next_pending` to avoid the read-then-remove race where
        two workers claim the same entry (#5079).
        """
        redis = await self._redis()
        ids = await redis.zrange(_PENDING_KEY, 0, 0)
        if not ids:
            return None
        entry_id = ids[0]
        entry_id = decode_redis_value(entry_id)
        raw = await redis.hgetall(sync_entry_key(entry_id))
        if not raw:
            # Orphaned zset member; clean it up so we don't loop forever.
            await redis.zrem(_PENDING_KEY, entry_id)
            return None
        return SyncQueueEntry.from_redis_mapping(raw)

    async def claim_next_pending(self) -> SyncQueueEntry | None:
        """Take the highest-priority pending entry, with status ``processing``.

        None when the queue is empty or another worker took this entry first. The entry stays with the caller
        for ``LEASE_S`` seconds; :meth:`process_one` moves that on while it works (#24148).
        """
        redis = await self._redis()
        ids = await redis.zrange(_PENDING_KEY, 0, 0)
        return await in_work.take(redis, decode_redis_value(ids[0])) if ids else None

    async def return_abandoned(self, every_entry: bool = False) -> int:
        """Queue the entries again whose worker ended during the work; returns how many there were (#24148).

        It counts as an attempt, so a document that ends the process each time is parked in the end.
        """
        redis, returned = await self._redis(), 0
        for entry_id in await in_work.to_judge(redis, every_entry):
            entry = await in_work.take_over(redis, entry_id)
            if entry is not None:
                await self.mark_failed(entry_id, "the worker ended during the work", entry.claim)
                returned += 1
        return returned

    async def mark_processing(self, entry_id: str) -> None:
        """Move an entry out of ``pending`` and set status = processing.

        Prefer :meth:`claim_next_pending` in worker loops — this helper is
        retained for tests and admin tooling that want an explicit
        transition.  The secondary ``pending_paths`` key stays set so a
        concurrent enqueue for the same path still dedups to this in-flight
        entry.
        """
        now = datetime.now(tz=timezone.utc).isoformat()
        redis = await self._redis()
        pipe = redis.pipeline()
        pipe.hset(
            sync_entry_key(entry_id),
            mapping={"status": SyncStatus.PROCESSING.value, "updated_at": now},
        )
        pipe.zrem(_PENDING_KEY, entry_id)
        pipe.zadd(_IN_WORK_KEY, {entry_id: in_work.lease_end()})
        await pipe.execute()

    async def mark_done(self, entry_id: str, status: SyncStatus = SyncStatus.DONE, claim: str | None = None) -> None:
        """Mark an entry complete and place it on the TTL-pruned done zset.

        Clears the ``pending_paths`` secondary key so a subsequent re-edit
        of the same path can be re-enqueued (#5080).
        """
        redis = await self._redis()
        raw = await redis.hgetall(sync_entry_key(entry_id))
        if not raw:
            raise KeyError(f"unknown sync entry: {entry_id}")
        entry = SyncQueueEntry.from_redis_mapping(raw)
        entry.status, entry.updated_at = status, datetime.now(tz=timezone.utc).isoformat()
        await self._end(entry, _DONE_KEY, claim)

    async def mark_failed(self, entry_id: str, error_msg: str, claim: str | None = None) -> SyncQueueEntry:
        """Record a failure; requeue if under :data:`MAX_ATTEMPTS`, else park.

        Returns the updated entry so callers can inspect the new status.
        """
        redis = await self._redis()
        raw = await redis.hgetall(sync_entry_key(entry_id))
        if not raw:
            raise KeyError(f"unknown sync entry: {entry_id}")
        entry = SyncQueueEntry.from_redis_mapping(raw)
        entry.attempts += 1
        entry.last_error = error_msg[:1000]  # cap — errors get large fast
        entry.updated_at = datetime.now(tz=timezone.utc).isoformat()

        if entry.attempts >= MAX_ATTEMPTS:
            entry.status = SyncStatus.FAILED
            if await self._end(entry, _FAILED_KEY, claim):
                logger.error("sync entry %s failed for good after %d attempts: %s", entry_id, entry.attempts, error_msg)
            return entry
        # Re-queue with the same priority class so it retries ahead of lower-priority work.
        if await self._to_pending(entry, claim):
            logger.warning(
                "sync entry %s attempt %d/%d failed: %s (requeued)", entry_id, entry.attempts, MAX_ATTEMPTS, error_msg
            )
        return entry

    # ------------------------------------------------------------------
    # Admin / introspection
    # ------------------------------------------------------------------

    async def list_entries(self, status: SyncStatus, limit: int = 100, offset: int = 0) -> List[SyncQueueEntry]:
        """List entries with the given status, newest first for non-pending.

        For ``pending`` the queue order (priority ascending) is returned so
        operators can see what is about to run.
        """
        redis = await self._redis()
        key = {
            SyncStatus.PENDING: _PENDING_KEY,
            SyncStatus.PROCESSING: _IN_WORK_KEY,
            SyncStatus.FAILED: _FAILED_KEY,
            SyncStatus.DONE: _DONE_KEY,
            SyncStatus.GONE: _DONE_KEY,
        }.get(status)
        if key is None:
            return []
        if status in (SyncStatus.DONE, SyncStatus.GONE):
            return await self._list_terminal(redis, status, limit, offset)
        stop = offset + limit - 1
        if status == SyncStatus.PENDING:
            ids = await redis.zrange(key, offset, stop)
        else:
            ids = await redis.zrevrange(key, offset, stop)
        return await self._load_entries(redis, ids)

    async def _load_entries(self, redis: Any, ids: List[Any]) -> List[SyncQueueEntry]:
        """Load the entries behind *ids*, skipping any whose hash has expired or cannot be read."""
        decoded = [decode_redis_value(i) for i in ids]
        entries = [readable(await redis.hgetall(sync_entry_key(i)), i) for i in decoded]
        return [entry for entry in entries if entry is not None]

    async def _list_terminal(self, redis: Any, status: SyncStatus, limit: int, offset: int) -> List[SyncQueueEntry]:
        """DONE and GONE share one zset: filter by status BEFORE applying offset and limit (#20968)."""
        matched: List[SyncQueueEntry] = []
        cursor, batch = 0, max(limit, 100)
        while len(matched) < offset + limit:
            ids = await redis.zrevrange(_DONE_KEY, cursor, cursor + batch - 1)
            if not ids:
                break
            cursor += len(ids)
            matched += [e for e in await self._load_entries(redis, ids) if e.status == status]
        return matched[offset : offset + limit]

    async def prune_done(self, older_than_seconds: int = DONE_TTL_SECONDS) -> int:
        """Delete done entries older than the cutoff and return the count."""
        cutoff = time.time() - older_than_seconds
        redis = await self._redis()
        old_ids = await redis.zrangebyscore(_DONE_KEY, min=0, max=cutoff)
        if not old_ids:
            return 0
        decoded = [decode_redis_value(i) for i in old_ids]
        pipe = redis.pipeline()
        for eid in decoded:
            pipe.delete(sync_entry_key(eid))
        pipe.zrem(_DONE_KEY, *decoded)
        await pipe.execute()
        return len(decoded)

    async def stats(self) -> Dict[str, int]:
        """Return counts per status for quick admin summaries."""
        redis = await self._redis()
        pipe = redis.pipeline()
        pipe.zcard(_PENDING_KEY)
        pipe.zcard(_IN_WORK_KEY)
        pipe.zcard(_FAILED_KEY)
        pipe.zcard(_DONE_KEY)
        pending, processing, failed, done = await pipe.execute()
        return {
            "pending": int(pending or 0),
            "processing": int(processing or 0),
            "failed": int(failed or 0),
            "done": int(done or 0),
        }

    # ------------------------------------------------------------------
    # Worker loop
    # ------------------------------------------------------------------

    async def process_one(
        self,
        processor: Callable[[SyncQueueEntry], Awaitable[None]],
    ) -> SyncQueueEntry | None:
        """Atomically claim one entry and pass it to ``processor``.

        Uses :meth:`claim_next_pending` so concurrent workers cannot both
        process the same entry (#5079).  The processor is an async callable
        that raises on failure.  Returns the processed entry (with its
        final status) or ``None`` if the queue was empty or another worker
        won the race.
        """
        entry = await self.claim_next_pending()
        if entry is None:
            return None
        try:
            await in_work.run_while_held(await self._redis(), entry, lambda: processor(entry))
        except asyncio.CancelledError:
            await self._give_back(entry)
            raise
        except in_work.ClaimLost as lost:  # the entry is the other worker's: nothing is recorded, no attempt counted
            logger.warning("sync entry %s: the claim on it was lost, its work was stopped", entry.id)
            if lost.overran:
                await self._index_again(entry)
            return entry
        except in_work.WorkStopped:
            logger.warning("sync entry %s: its claim was not confirmed in time, it goes back to the queue", entry.id)
            await self._give_back(entry)
            return entry
        except DocumentGone as gone:
            logger.warning("sync entry %s dropped, file gone: %s (%s)", entry.id, entry.document_path, gone)
            await self.mark_done(entry.id, SyncStatus.GONE, entry.claim)
            entry.status = SyncStatus.GONE
            return entry
        except Exception as exc:  # noqa: BLE001 — worker must survive any failure
            return await self.mark_failed(entry.id, str(exc), entry.claim)
        await self.mark_done(entry.id, claim=entry.claim)
        entry.status = SyncStatus.DONE
        return entry

    async def _index_again(self, entry: SyncQueueEntry) -> None:
        """Queue the document once more: a late write of the lost work may lie on top of the other worker's (#24247).

        The chunk store cannot refuse a write by the age of its claim, so it is put right by the next run. The other
        worker's entry stays as it is: while it is in work, only a note is left that one more is due. The new entry
        goes on with its count of attempts, and a document that is parked as failed stays so: else one that loses
        its worker each time would come back without end.
        """
        try:
            redis = await self._redis()
            other = readable(await redis.hgetall(sync_entry_key(entry.id)), entry.id) or entry
            if other.status == SyncStatus.FAILED:
                logger.error("sync entry %s: a late write on a document that is parked as failed", entry.id)
                return
            again = SyncQueueEntry(str(uuid.uuid4()), entry.document_path, entry.reason, attempts=other.attempts)
            await self._enqueue(again, late_write=True)
        except Exception as exc:  # noqa: BLE001 - worker must survive any failure
            logger.error(
                "sync entry %s: a late write was not followed by a new run: %s", entry.id, describe_failure(exc)
            )

    async def _give_back(self, entry: SyncQueueEntry) -> None:
        """A worker that is stopped returns its entry at once; no attempt is counted, the document did nothing."""
        try:
            async with asyncio.timeout(_GIVE_BACK_TIMEOUT_S):
                await self._to_pending(entry, entry.claim)
        except Exception as exc:  # noqa: BLE001 - the end of its time returns it
            logger.warning("sync entry %s not handed back at the stop: %s", entry.id, describe_failure(exc))


def _recorded(recorded: bool, entry: SyncQueueEntry) -> bool:
    """*recorded*, with a line in the log where another worker has the entry by now, or has finished it."""
    if not recorded:
        logger.warning("sync entry %s: a late result is not recorded, another worker has or had it", entry.id)
    return recorded


# ---------------------------------------------------------------------------
# Singleton accessor
# ---------------------------------------------------------------------------


_queue: DocumentSyncQueue | None = None


def get_document_sync_queue() -> DocumentSyncQueue:
    """Return the process-wide :class:`DocumentSyncQueue` singleton."""
    global _queue
    if _queue is None:
        _queue = DocumentSyncQueue()
    return _queue


# ---------------------------------------------------------------------------
# Worker that processes queue entries by re-indexing via DocIndexerService
# ---------------------------------------------------------------------------


async def _raise_if_gone(path: Any) -> None:
    """Raise DocumentGone only for a confirmed missing path; any other stat error propagates and is retried."""
    try:
        await asyncio.to_thread(path.stat)
    except (FileNotFoundError, NotADirectoryError) as e:
        raise DocumentGone(f"File no longer exists: {path}") from e


async def _reindex_processor(entry: SyncQueueEntry) -> None:
    """Processor that re-indexes the document referenced by ``entry``.

    Imported lazily to avoid circular imports between ``doc_indexer`` and
    ``sync_queue`` (DocIndexerService enqueues onto this queue).
    """
    from pathlib import Path

    from services.knowledge.doc_indexer import get_doc_indexer_service

    await _raise_if_gone(Path(entry.document_path))
    indexer = get_doc_indexer_service()
    if not await indexer.initialize():
        raise RuntimeError("DocIndexerService initialization failed")
    result = await indexer.index_file(Path(entry.document_path), force=True)
    if result.failed:
        # Surface the underlying reason so mark_failed has a useful message.
        raise RuntimeError("; ".join(result.errors) if result.errors else "indexing failed")


class SyncQueueWorker:
    """Background task that drains :class:`DocumentSyncQueue` continuously."""

    def __init__(
        self,
        queue: DocumentSyncQueue | None = None,
        idle_sleep_seconds: float = 2.0,
        processor: Callable[[SyncQueueEntry], Awaitable[None]] | None = None,
    ) -> None:
        self._queue = queue or get_document_sync_queue()
        self._idle_sleep = idle_sleep_seconds
        self._processor = processor or _reindex_processor
        self._running = False
        self._task = None
        self._look_again_at = 0.0
        self._every_entry_judged = False

    async def run(self) -> None:
        """Process entries until stopped.  Intended to be scheduled as a task."""
        self._running = True
        logger.info("SyncQueueWorker started")
        try:
            while self._running:
                try:
                    await self._return_abandoned()
                    honour_pending_cancellation()  # a stop that the Redis client answered with its own error
                    processed = await self._queue.process_one(self._processor)
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001
                    logger.exception("SyncQueueWorker loop error")
                    processed = None
                honour_pending_cancellation()
                if processed is None:
                    await asyncio.sleep(self._idle_sleep)
        finally:
            self._running = False
            logger.info("SyncQueueWorker stopped")

    async def _return_abandoned(self) -> None:
        """Three times within the span a worker holds an entry; at every entry until that went through once.

        A look that fails does not keep the worker from its documents; the next one is made at its usual time.
        """
        if time.monotonic() < self._look_again_at:
            return
        self._look_again_at = time.monotonic() + in_work.LEASE_S / 3
        try:
            await self._queue.return_abandoned(every_entry=not self._every_entry_judged)
            self._every_entry_judged = True
        except Exception as exc:  # noqa: BLE001 - the documents that wait are processed all the same
            logger.warning("the look for documents cut off during the work failed: %s", describe_failure(exc))

    def stop(self) -> None:
        self._running = False


def serialize_entry_for_api(entry: SyncQueueEntry) -> Dict[str, Any]:
    """Shape an entry for JSON responses (used by the admin endpoint)."""
    return entry.to_dict()


__all__ = [
    "DONE_TTL_SECONDS",
    "DocumentSyncQueue",
    "MAX_ATTEMPTS",
    "DocumentGone",
    "SyncQueueEntry",
    "SyncQueueWorker",
    "SyncReason",
    "SyncStatus",
    "get_document_sync_queue",
    "serialize_entry_for_api",
]
