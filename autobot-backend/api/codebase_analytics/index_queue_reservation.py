# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Reserve a queued index entry instead of removing it, so a drain that dies cannot lose the request (#23264).

The drain used to take an entry out of the durable queue list with ``LREM`` before it claimed the source and
launched the job; a worker that died in between left the request nowhere. Now one script moves the entry from
the queue list into a sorted set scored by its expiry (ms). The drain acknowledges (``ZREM``) after the job
launched, or after a deliberate drop or re-queue, and nowhere else. A reservation that expired is put back on
the queue by recovery and by the drain, but only when no live run claim names its source: a live job is
never launched twice.

Time is Redis's: the scripts stamp an expiry and read "now" from ``TIME``, so workers on nodes with skewed
clocks agree on when a reservation lapsed.
"""

import json
from typing import Dict

from api.codebase_analytics.index_dedup import LOCAL_ONLY, UNREADABLE, entry_key, live_task_for
from autobot_shared.env_registry_analytics import INDEX_RESERVATION_TTL_DEFAULT_S
from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client

logger = get_logger(__name__)

QUEUE_REDIS_KEY = "codebase:index_queue"  # the durable queue list (#1717)
RESERVED_REDIS_KEY = "codebase:index_queue_reserved"  # sorted set: raw entry -> expiry (ms)
MS_PER_S = 1000
INDEX_RESERVATION_TTL_S = env_int_clamped(
    "AUTOBOT_CODEBASE_INDEX_RESERVATION_TTL_S", INDEX_RESERVATION_TTL_DEFAULT_S, 1
)

# The Redis clock in ms, as a script prefix.
_NOW_MS_LUA = """
local t = redis.call('TIME')
local now = t[1] * 1000 + math.floor(t[2] / 1000)
"""

# KEYS[1] = queue list, KEYS[2] = reserved set; ARGV[1] = raw entry, ARGV[2] = the reservation's length (ms). Returns
# the entry, or nil when it is already gone (another worker consumed it). The removal and the reservation, scored
# by its expiry on the Redis clock, are one step.
_RESERVE_LUA = _NOW_MS_LUA + """
if redis.call('LREM', KEYS[1], 1, ARGV[1]) == 0 then return nil end
redis.call('ZADD', KEYS[2], now + ARGV[2], ARGV[1])
return ARGV[1]
"""

# KEYS[1] = reserved set. The reservations whose expiry the Redis clock has passed, as member, score, member, ...
_LAPSED_LUA = _NOW_MS_LUA + """
return redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', now, 'WITHSCORES')
"""

# The guard of a settle: KEYS[1] = reserved set; ARGV[1] = raw entry, ARGV[2] = the expiry score read with the
# snapshot. A newer reservation of the same raw entry carries another score, so a stale snapshot cannot touch it.
_SAME_RESERVATION_LUA = """
local score = redis.call('ZSCORE', KEYS[1], ARGV[1])
if not score or tonumber(score) ~= tonumber(ARGV[2]) then return 0 end
redis.call('ZREM', KEYS[1], ARGV[1])
"""

# KEYS[2] = queue list. 1 = this call moved it back, 0 = that reservation is gone (acknowledged, re-queued by
# another worker, or reserved anew), so it is never queued twice.
_REQUEUE_LUA = _SAME_RESERVATION_LUA + """
redis.call('RPUSH', KEYS[2], ARGV[1])
return 1
"""

# 1 = that reservation was dropped, 0 = it is gone or newer.
_DROP_LUA = _SAME_RESERVATION_LUA + "return 1"


def entry_raw(entry: dict) -> str:
    """The queue's serialisation of an entry: the process-local marker is not part of what Redis holds."""
    return json.dumps({k: v for k, v in entry.items() if k != LOCAL_ONLY}, default=str)


def _text(value) -> str:
    return value.decode("utf-8") if isinstance(value, bytes) else value


async def reserve_entry(redis, entry: dict) -> bool:
    """Move the entry from the queue into the reserved set, atomically. False = it was already gone."""
    length_ms = INDEX_RESERVATION_TTL_S * MS_PER_S
    moved = await redis.eval(_RESERVE_LUA, 2, QUEUE_REDIS_KEY, RESERVED_REDIS_KEY, entry_raw(entry), length_ms)
    return moved is not None


async def ack_entry(redis, entry: dict) -> bool:
    """Acknowledge a reservation: the job launched, or the entry was deliberately dropped or re-queued."""
    return bool(await redis.zrem(RESERVED_REDIS_KEY, entry_raw(entry)))


async def _source_is_live(entry: dict) -> bool | None:
    """Whether a live run claim names the entry's source; None = the claim cannot be read (fail closed)."""
    holder = await live_task_for(entry_key(entry))  # one read: a failed read is never taken for "no holder"
    return None if holder is UNREADABLE else holder is not None


async def _settle_expired(redis, raw: str, score: str) -> int:
    """One lapsed reservation: dropped when its source runs, else back on the queue. 1 = re-queued.

    Both moves hold only while the reservation still has the expiry read with the snapshot (``score``).
    """
    try:
        entry = json.loads(raw)
    except ValueError:
        logger.warning("Reserved index entry is not readable and is dropped: %.80s", raw)
        await redis.eval(_DROP_LUA, 1, RESERVED_REDIS_KEY, raw, score)  # logged once: no later pass meets it again
        return 0
    live = await _source_is_live(entry)
    if live is None:
        return 0  # a claim that cannot be read is not proof that none exists: keep the reservation
    if live:
        logger.info("Reserved index entry for %s dropped: its source already runs", entry_key(entry))
        await redis.eval(_DROP_LUA, 1, RESERVED_REDIS_KEY, raw, score)
        return 0
    return int(await redis.eval(_REQUEUE_LUA, 2, RESERVED_REDIS_KEY, QUEUE_REDIS_KEY, raw, score))


async def requeue_expired(redis) -> int:
    """Put the lapsed reservations of sources that do not run back on the queue; returns how many."""
    flat = await redis.eval(_LAPSED_LUA, 1, RESERVED_REDIS_KEY)
    requeued = 0
    for raw, score in zip(flat[::2], flat[1::2]):
        requeued += await _settle_expired(redis, _text(raw), _text(score))
    if requeued:
        logger.warning("Re-queued %d index entries whose reservation lapsed (#23264)", requeued)
    return requeued


async def _reserved_count(redis) -> int:
    return await redis.zcard(RESERVED_REDIS_KEY)


async def outstanding_reservations() -> int:
    """How many reservations are held, lapsed or not: each is work a drain has not settled yet (#23264).

    0 when Redis cannot be asked: the chain then ends, but the reservation survives for the next ``requeue_lapsed``.
    """
    return await _on_queue_redis(_reserved_count) or 0


async def _on_queue_redis(operation, *args):
    """Run a reservation operation on the analytics Redis. None = Redis could not be asked (non-fatal)."""
    try:
        redis = await get_async_redis_client(database="analytics")
        if redis:
            return await operation(redis, *args)
    except Exception as e:
        logger.warning("Redis queue reservation failed (non-fatal): %s", e)
    return None


async def pop_queue_entry_redis(entry: Dict) -> bool | None:
    """Reserve an entry out of the Redis queue, by value, never another worker's head (#1717, #23264).

    The reservation is the claim: True = this call moved the entry into the reserved set, so this worker alone may
    start it (and must acknowledge it with ``ack_queue_entry_redis``); False = the entry is already gone (another
    worker consumed it); None = Redis could not be asked (the entry is local only).
    """
    return await _on_queue_redis(reserve_entry, entry)


async def ack_queue_entry_redis(entry: Dict) -> None:
    """Acknowledge a reservation once its job launched, or the entry was deliberately dropped or re-queued (#23264)."""
    await _on_queue_redis(ack_entry, entry)


async def requeue_lapsed() -> None:
    """Put back the entries a drain reserved and died holding, when no live run claim names their source (#23264)."""
    await _on_queue_redis(requeue_expired)
