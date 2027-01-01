# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Delete tombstone for the Redis conversation cache, and the one write point that honours it (#23333).

``chat:conversation:{id}`` is a projection of ``chat_sessions``. A background refill that read the history
before a delete could write it back after the delete had cleared the cache, leaving a deleted chat's text in
Redis. The delete now writes ``chat:deleted:{id}`` BEFORE it drops the cache, and every cache writer goes
through :func:`set_unless_deleted`, which refuses the write while the marker exists. The check and the write are
one ``WATCH``/``MULTI`` transaction, so a marker written between them aborts the write instead of losing the race.

A cheap ``chat_sessions`` existence check is deliberately not added: it would be a file read per refill and
could not be atomic with the SET, whereas the marker covers exactly the window that matters.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Callable

from redis.exceptions import WatchError

from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client, get_redis_client
from autobot_shared.ssot_config import config
from autobot_shared.ssot_constants import REDIS_KEY
from chat_history.file_io import run_in_chat_io_executor
from constants.ttl_constants import TTL_1_HOUR, TTL_7_DAYS

logger = get_logger(__name__)

#: The ONE Redis database every session-keyed chat writer and the tombstone use. ``WATCH`` cannot span databases, so a
#: writer on another one would make the guard a silent no-op; every such client is obtained through the two accessors
#: below, never by a literal database name at the call site.
CHAT_REDIS_DATABASE = "main"


def get_chat_redis():
    """The sync chat-history client (``ChatHistoryManager.redis_client``), on :data:`CHAT_REDIS_DATABASE`."""
    return get_redis_client(async_client=False, database=CHAT_REDIS_DATABASE)


async def get_chat_async_redis():
    """The async client the chat workflow, token tracker and rolling summary hold, on :data:`CHAT_REDIS_DATABASE`."""
    return await get_async_redis_client(database=CHAT_REDIS_DATABASE)


#: Seconds the marker outlives a delete (``AUTOBOT_CHAT_DELETE_TOMBSTONE_TTL``); it must exceed any in-flight refill.
TOMBSTONE_TTL: int = env_int_clamped("AUTOBOT_CHAT_DELETE_TOMBSTONE_TTL", TTL_1_HOUR, min_v=60, max_v=TTL_7_DAYS)
#: Tries made to drop a deleted session's cache keys before the delete is reported unclean.
CACHE_DROP_ATTEMPTS: int = env_int_clamped("AUTOBOT_CHAT_CACHE_DROP_ATTEMPTS", 3, min_v=1, max_v=10)
#: Seconds a chat handler with no Redis client waits before asking again (``AUTOBOT_CHAT_REDIS_REACQUIRE_INTERVAL_S``).
REDIS_REACQUIRE_INTERVAL_S: int = env_int_clamped("AUTOBOT_CHAT_REDIS_REACQUIRE_INTERVAL_S", 30, min_v=1, max_v=3600)


def tombstone_key(session_id: str) -> str:
    return f"{REDIS_KEY.CHAT_DELETED_PREFIX}{session_id}"


async def mark_deleted(redis_client, session_id: str) -> bool:
    """Write the marker (sync client), retrying a bounded number of times. False when it still could not be written."""
    if not redis_client:
        return True
    for attempt in range(1, CACHE_DROP_ATTEMPTS + 1):
        try:
            await run_in_chat_io_executor(redis_client.set, tombstone_key(session_id), "1", ex=TOMBSTONE_TTL)
            return True
        except Exception as e:  # noqa: BLE001
            logger.warning("Tombstone write for %s failed (%d/%d): %r", session_id, attempt, CACHE_DROP_ATTEMPTS, e)
    logger.error("Delete tombstone for session %s not written after %d tries", session_id, CACHE_DROP_ATTEMPTS)
    return False


async def clear_deleted(redis_client, session_id: str) -> bool:
    """Remove the marker (sync client) so a delete that did not happen leaves the chat live. False on failure."""
    if not redis_client:
        return True
    try:
        await run_in_chat_io_executor(redis_client.delete, tombstone_key(session_id))
        return True
    except Exception as e:  # noqa: BLE001
        logger.error("Could not clear delete tombstone for session %s: %r", session_id, e)
        return False


_NOT_WRITTEN = "Write for session %s not made: its delete marker changed, or the Redis connection was lost"


async def run_unless_deleted(redis, session_id: str, queue: Callable[[Any], None]) -> bool:
    """Run the commands *queue* adds to a transaction, only while the tombstone is absent (async client).

    The one WATCH/EXISTS/MULTI/EXEC skeleton every session-keyed writer shares. A marker written between the
    check and EXEC aborts the transaction (``WatchError``): the delete won, nothing is written. True when written.
    """
    marker = tombstone_key(session_id)
    async with redis.pipeline(transaction=True) as pipe:
        try:
            await pipe.watch(marker)
            if await pipe.exists(marker):
                return False
            pipe.multi()
            queue(pipe)
            await pipe.execute()
            return True
        except WatchError:  # a connection error inside the transaction reads the same (#24448)
            logger.warning(_NOT_WRITTEN, session_id)
            return False


def run_unless_deleted_sync(redis, session_id: str, queue: Callable[[Any], None]) -> bool:
    """:func:`run_unless_deleted` for the sync client the chat history manager holds; run it in the chat executor."""
    marker = tombstone_key(session_id)
    with redis.pipeline(transaction=True) as pipe:
        try:
            pipe.watch(marker)
            if pipe.exists(marker):
                return False
            pipe.multi()
            queue(pipe)
            pipe.execute()
            return True
        except WatchError:  # a connection error inside the transaction reads the same (#24448)
            logger.warning(_NOT_WRITTEN, session_id)
            return False


async def set_unless_deleted(redis, session_id: str, key: str, value: str, ttl: int) -> bool:
    """Atomically SET *key* only while the session's tombstone is absent (async client). True when written."""
    return await run_unless_deleted(redis, session_id, lambda pipe: pipe.set(key, value, ex=ttl))


def add_to_recent(session_id: str) -> Callable[[Any], None]:
    """The ``chat:recent`` member write, as the operation :func:`run_unless_deleted_sync` guards (#23333)."""
    return lambda pipe: pipe.zadd(REDIS_KEY.CHAT_RECENT, {session_id: time.time()})


async def is_deleted(redis, session_id: str) -> bool:
    """True while the session's tombstone exists (async client). Read paths use it to refuse a stale cache entry."""
    return bool(await redis.exists(tombstone_key(session_id)))


async def chat_was_deleted(session_id: str) -> bool:
    """For writers of a chat's saved memory (#23894). A marker that cannot be read counts as absent."""
    try:
        redis = await get_chat_async_redis()
        return redis is not None and await is_deleted(redis, session_id)
    except Exception as e:  # noqa: BLE001 - an unreachable Redis must not stop every memory write
        logger.warning("Could not read the delete tombstone of session %s: %r", session_id, e)
        return False


async def _drop_history_copy(redis_client, session_id: str) -> bool:
    """One bounded try (#24448): the save holds the chat's lease, and the client already retries by itself."""
    try:
        delete = run_in_chat_io_executor(redis_client.delete, f"chat:session:{session_id}")
        await asyncio.wait_for(delete, timeout=config.timeout.redis_op)
        return True
    except Exception as e:  # noqa: BLE001 - incl. TimeoutError
        logger.error("Cache for session %s not cleared: %r", session_id, e)
        return False


async def drop_session_cache(redis_client, session_id: str, *, history_copy_only: bool = False) -> bool:
    """Delete a deleted session's cache keys (sync client), retrying a bounded number of times. False if failing.

    With *history_copy_only* the chat is live (#24448): only ``chat:session:{id}`` goes, in one bounded try.
    """
    if not redis_client:
        return True
    if history_copy_only:
        return await _drop_history_copy(redis_client, session_id)
    from chat_history.session_token_tracker import token_tracker_key  # lazy: the tracker imports this module

    keys = (
        f"chat:session:{session_id}",
        f"{REDIS_KEY.CHAT_CONVERSATION_PREFIX}{session_id}",
        token_tracker_key(session_id),  # the deleted chat's counters go with it, in the same bounded retry
    )
    for attempt in range(1, CACHE_DROP_ATTEMPTS + 1):
        try:
            await run_in_chat_io_executor(redis_client.delete, *keys)  # #361: off-loop
            await run_in_chat_io_executor(redis_client.zrem, REDIS_KEY.CHAT_RECENT, session_id)
            return True
        except Exception as e:  # noqa: BLE001
            logger.warning("Cache drop for session %s failed (%d/%d): %r", session_id, attempt, CACHE_DROP_ATTEMPTS, e)
    logger.error("Cache for session %s not cleared after %d tries", session_id, CACHE_DROP_ATTEMPTS)
    return False
