# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Consumer for ``mesh:reembed_queue`` (#20535).

``staleness_propagator.enqueue_for_reembedding`` pushes the doc ids that staleness
propagation flagged. This drains them into the document re-index queue
(``DocIndexerService.enqueue_reindex``), which already dedups by path and retries
the embedding itself, so handing the same id over twice is harmless.

* One consumer: a ``LeaderLease`` elects the worker allowed to drain.
* Crash-safe: each item is moved to a processing list first and leaves it in one step with its next
  place. Every tick begins by returning what an earlier one left there to the queue.
* Fenced: every one of these steps checks in Redis that this worker still holds the lease, so a worker
  that was paused past its lease changes nothing any more; its successor has the item (#21781).
* Bounded: an item that fails ``MAX_ATTEMPTS`` times, or names no file, goes to
  ``mesh:reembed_dead`` for inspection instead of looping forever. Each queue entry carries its own
  count of failed attempts, so two entries of one document do not use up one budget.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Awaitable, Callable

from autobot_shared.env_registry_mesh_reembed import (
    REEMBED_BATCH_BOUNDS,
    REEMBED_INTERVAL_BOUNDS_S,
    REEMBED_INTERVAL_DEFAULT_S,
    REEMBED_LEASE_TTL_BOUNDS_MS,
    REEMBED_MAX_ATTEMPTS_BOUNDS,
    reembed_lease_ttl_default_ms,
    reembed_lease_ttl_min_ms,
)
from autobot_shared.env_utils import env_flag, env_int_clamped
from autobot_shared.leader_lease import LeaderLease
from autobot_shared.logging_manager import get_logger
from autobot_shared.paths import project_root
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.redis_utils import decode_redis_value

logger = get_logger(__name__)

# Spelled out here (the unconnected-code gate resolves a key from the reading file); a test pins it
# to the producer's key.
QUEUE_KEY = "mesh:reembed_queue"
PROCESSING_KEY = "mesh:reembed_processing"
DEAD_KEY = "mesh:reembed_dead"
LEASE_KEY = "mesh:reembed:leader"


#: Move the first item of KEYS[2] to the end of KEYS[3] while ARGV[1] holds the lease KEYS[1]: {held, item}.
_MOVE_LUA = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then
  return {0, false}
end
return {1, redis.call('LMOVE', KEYS[2], KEYS[3], 'LEFT', 'RIGHT')}
"""

#: Take ARGV[2] off the processing list KEYS[2] and, if ARGV[3] is given, put that on KEYS[3]: while ARGV[1] holds the
#: lease KEYS[1], and only if the item was there.
_SETTLE_LUA = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] or redis.call('LREM', KEYS[2], 1, ARGV[2]) == 0 then
  return 0
end
if ARGV[3] then
  redis.call('RPUSH', KEYS[3], ARGV[3])
end
return 1
"""


def interval_s_from_env() -> int:
    """Seconds between drain passes, read from the environment now."""
    return env_int_clamped("AUTOBOT_MESH_REEMBED_INTERVAL_S", REEMBED_INTERVAL_DEFAULT_S, *REEMBED_INTERVAL_BOUNDS_S)


def lease_ttl_ms_from_env() -> int:
    """Lease TTL read from the environment now; unset, it follows the interval as read now (#21102).

    It never ends before the holder comes back to refresh it (#21781).
    """
    interval_s = interval_s_from_env()
    ttl_ms = env_int_clamped(
        "AUTOBOT_MESH_REEMBED_LEASE_TTL_MS", reembed_lease_ttl_default_ms(interval_s), *REEMBED_LEASE_TTL_BOUNDS_MS
    )
    return max(ttl_ms, reembed_lease_ttl_min_ms(interval_s))


def batch_from_env() -> int:
    """The most items one drain takes, read from the environment now."""
    return env_int_clamped("AUTOBOT_MESH_REEMBED_BATCH", 100, *REEMBED_BATCH_BOUNDS)


ENABLED = env_flag("AUTOBOT_MESH_REEMBED_ENABLED", True)
INTERVAL_S = interval_s_from_env()
BATCH = batch_from_env()
# The lease outlives the interval plus a worst-case drain (BATCH items), and drain() also refreshes it
# as it goes, so a second worker never takes it mid-drain and re-queues this worker's in-flight items.
LEASE_TTL_MS = lease_ttl_ms_from_env()
MAX_ATTEMPTS = env_int_clamped("AUTOBOT_MESH_REEMBED_MAX_ATTEMPTS", 3, *REEMBED_MAX_ATTEMPTS_BOUNDS)

PROJECT_ROOT = project_root()  # #18101: the canonical resolver, not a depth

Reindex = Callable[[str], Awaitable[Any]]


async def enqueue_reindex(path: str) -> None:
    """Hand *path* to the durable sync queue. That takes Redis alone, not the indexer's own stores (#21781)."""
    from services.knowledge.sync_queue import SyncReason, get_document_sync_queue

    await get_document_sync_queue().enqueue_sync(path, SyncReason.CONTENT_CHANGED)


def resolve_doc_path(doc_id: str, root: Path = PROJECT_ROOT) -> str | None:
    """Absolute path of the file *doc_id* names, or None if it names none inside *root*."""
    try:
        candidate = (root / doc_id).resolve()
    except ValueError:  # a NUL in it: no file has such a name
        return None
    if candidate.is_relative_to(root.resolve()) and candidate.is_file():
        return str(candidate)
    return None


def _entry(raw: str) -> tuple[str, int]:
    """The doc id and the failed attempts of a queue entry: a plain id as the producer writes it, or :func:`_retry`."""
    if raw.startswith("{"):
        try:
            entry = json.loads(raw)
            return str(entry["doc_id"]), int(entry["attempts"])
        except (KeyError, OverflowError, TypeError, ValueError):  # OverflowError: a count such as 1e999
            pass  # a file whose name begins with a brace
    return raw, 0


def _retry(doc_id: str, attempts: int) -> str:
    return json.dumps({"doc_id": doc_id, "attempts": attempts})


class ReembedConsumer:
    """Drains ``mesh:reembed_queue``; only the lease holder does so."""

    def __init__(self, redis: Any = None, reindex: Reindex = enqueue_reindex, root: Path = PROJECT_ROOT) -> None:
        self._redis = redis
        self._reindex = reindex
        self._root = root
        self.lease = LeaderLease(
            key=LEASE_KEY,
            database="main",
            ttl_ms=LEASE_TTL_MS,
            refresh_s=INTERVAL_S,
            poll_s=INTERVAL_S,
            label="Mesh re-embed consumer",
            client_factory=self._lease_client,
        )

    async def _lease_client(self, database: str = "main") -> Any:
        """The lease shares the consumer's Redis client (both are the main DB).

        Asked for again while there is none, so a start during an outage only waits for Redis (#21781).
        """
        if self._redis is None:
            self._redis = await get_async_redis_client(database=database)
        return self._redis

    async def _move(self, source: str, destination: str) -> Any:
        """The item moved from *source* to *destination*, or None: nothing there, or the lease is another's."""
        keys = (LEASE_KEY, source, destination)
        held, raw = await self._redis.eval(_MOVE_LUA, len(keys), *keys, self.lease.worker_id)
        return raw if held else None

    async def recover_orphans(self) -> int:
        """Return the items that were taken but never finished to the queue, a previous leader's or this one's."""
        moved = 0
        while await self._move(PROCESSING_KEY, QUEUE_KEY) is not None:
            moved += 1
        if moved:
            logger.warning("Re-embed consumer: returned %d unfinished items to the queue", moved)
        return moved

    async def dead_letters(self) -> list[str]:
        """Doc ids given up on, for inspection; reported whenever a worker takes the lease."""
        return [decode_redis_value(item) for item in await self._redis.lrange(DEAD_KEY, 0, -1)]

    async def drain(self) -> int:
        """Handle the items queued now, at most ``BATCH``; returns how many were taken.

        The length is read once, so an id that fails and is re-pushed waits for the next pass instead
        of being retried straight away (a short outage would otherwise dead-letter it). The lease is
        refreshed before each item; if another worker holds it now, the drain stops.
        """
        pending = min(BATCH, int(await self._redis.llen(QUEUE_KEY)))
        taken = 0
        while taken < pending:
            if await self.lease.hold_or_refresh() is False:
                break
            raw = await self._move(QUEUE_KEY, PROCESSING_KEY)
            if raw is None:
                break
            taken += 1
            await self._handle(decode_redis_value(raw))
        return taken

    async def _handle(self, raw: str) -> None:
        doc_id, attempts = _entry(raw)
        try:
            path = resolve_doc_path(doc_id, self._root)
            if path is not None:
                await self._reindex(path)
        except Exception as exc:
            await self._failed(raw, doc_id, attempts + 1, exc)
            return
        if path is None:
            await self._dead_letter(raw, doc_id, "no such file")
            return
        await self._settle(raw)

    async def _settle(self, raw: str, destination: str = DEAD_KEY, following: str | None = None) -> bool:
        """Take the entry off the processing list and put *following* on *destination*, both or neither (#21781).

        False when it is no longer this worker's: the successor has returned it to the queue. When Redis fails here,
        the entry stays on the list and the next tick takes it up again.
        """
        keys = (LEASE_KEY, PROCESSING_KEY, destination)
        entries = [raw] if following is None else [raw, following]  # an empty id is one too, and gets its dead letter
        settled = await self._redis.eval(_SETTLE_LUA, len(keys), *keys, self.lease.worker_id, *entries)
        if not settled:
            logger.warning("Re-embed: the lease ended while an item was in hand; the next holder takes it again")
        return bool(settled)

    async def _failed(self, raw: str, doc_id: str, attempts: int, exc: Exception) -> None:
        if attempts >= MAX_ATTEMPTS:
            await self._dead_letter(raw, doc_id, f"{attempts} attempts: {exc}")
        elif await self._settle(raw, QUEUE_KEY, _retry(doc_id, attempts)):
            logger.warning("Re-embed of %s failed (attempt %d): %s", doc_id, attempts, exc)

    async def _dead_letter(self, raw: str, doc_id: str, reason: str) -> None:
        if await self._settle(raw, DEAD_KEY, doc_id):
            logger.error("Re-embed dead-lettered %s: %s", doc_id, reason)

    async def _tick(self) -> None:
        """One pass of the lease holder. Nothing is in hand now, so what is on the processing list was left there."""
        await self.recover_orphans()
        await self.drain()

    async def _on_acquired(self) -> None:
        dead = await self.dead_letters()
        if dead:
            logger.warning("Re-embed dead-letter list holds %d items (%s)", len(dead), DEAD_KEY)

    async def run(self) -> None:
        """Contest the lease forever; drain while holding it."""
        await self.lease.run(on_tick=self._tick, on_acquired=self._on_acquired)


async def start_reembed_consumer() -> tuple[ReembedConsumer, Any]:
    """Build the consumer and retain its task, which asks for the main Redis DB itself."""
    from autobot_shared.async_compat import fire_and_forget

    consumer = ReembedConsumer()
    return consumer, fire_and_forget(consumer.run(), name="mesh-reembed-consumer")
