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
never launched twice. Every function takes the Redis client, so the callers keep their one accessor.
"""

import json
import time

from api.codebase_analytics.index_dedup import LOCAL_ONLY, claim_redis, entry_key, running_task_for
from autobot_shared.env_registry_analytics import INDEX_RESERVATION_TTL_DEFAULT_S
from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

QUEUE_REDIS_KEY = "codebase:index_queue"  # the durable queue list (#1717)
RESERVED_REDIS_KEY = "codebase:index_queue_reserved"  # sorted set: raw entry -> expiry (ms)
INDEX_RESERVATION_TTL_S = env_int_clamped(
    "AUTOBOT_CODEBASE_INDEX_RESERVATION_TTL_S", INDEX_RESERVATION_TTL_DEFAULT_S, 1
)

# KEYS[1] = queue list, KEYS[2] = reserved set; ARGV[1] = raw entry, ARGV[2] = expiry. Returns the entry, or nil
# when it is already gone (another worker consumed it). The removal and the reservation are one step.
_RESERVE_LUA = """
if redis.call('LREM', KEYS[1], 1, ARGV[1]) == 0 then return nil end
redis.call('ZADD', KEYS[2], ARGV[2], ARGV[1])
return ARGV[1]
"""

# KEYS[1] = reserved set, KEYS[2] = queue list; ARGV[1] = raw entry. 1 = this call moved it back, 0 = it was not
# reserved any more (acknowledged, or re-queued by another worker), so it is never queued twice.
_REQUEUE_LUA = """
if redis.call('ZREM', KEYS[1], ARGV[1]) == 0 then return 0 end
redis.call('RPUSH', KEYS[2], ARGV[1])
return 1
"""


def entry_raw(entry: dict) -> str:
    """The queue's serialisation of an entry: the process-local marker is not part of what Redis holds."""
    return json.dumps({k: v for k, v in entry.items() if k != LOCAL_ONLY}, default=str)


def _now_ms() -> float:
    return time.time() * 1000


def _text(value) -> str:
    return value.decode("utf-8") if isinstance(value, bytes) else value


async def reserve_entry(redis, entry: dict) -> bool:
    """Move the entry from the queue into the reserved set, atomically. False = it was already gone."""
    expiry = _now_ms() + INDEX_RESERVATION_TTL_S * 1000
    moved = await redis.eval(_RESERVE_LUA, 2, QUEUE_REDIS_KEY, RESERVED_REDIS_KEY, entry_raw(entry), expiry)
    return moved is not None


async def ack_entry(redis, entry: dict) -> bool:
    """Acknowledge a reservation: the job launched, or the entry was deliberately dropped or re-queued."""
    return bool(await redis.zrem(RESERVED_REDIS_KEY, entry_raw(entry)))


async def _source_is_live(entry: dict) -> bool | None:
    """Whether a live run claim names the entry's source; None = the claim cannot be read (fail closed)."""
    key = entry_key(entry)
    if await claim_redis(key) is None:
        return None
    return await running_task_for(key) is not None


async def _settle_expired(redis, raw: str) -> int:
    """One lapsed reservation: dropped (acknowledged) when its source runs, else back on the queue. 1 = re-queued."""
    try:
        entry = json.loads(raw)
    except ValueError:
        logger.warning("Reserved index entry is not readable and stays reserved: %.80s", raw)
        return 0
    live = await _source_is_live(entry)
    if live is None:
        return 0  # a claim that cannot be read is not proof that none exists: keep the reservation
    if live:
        logger.info("Reserved index entry for %s dropped: its source already runs", entry_key(entry))
        await redis.zrem(RESERVED_REDIS_KEY, raw)
        return 0
    return int(await redis.eval(_REQUEUE_LUA, 2, RESERVED_REDIS_KEY, QUEUE_REDIS_KEY, raw))


async def requeue_expired(redis) -> int:
    """Put the lapsed reservations of sources that do not run back on the queue; returns how many."""
    requeued = 0
    for raw in await redis.zrangebyscore(RESERVED_REDIS_KEY, "-inf", _now_ms()):
        requeued += await _settle_expired(redis, _text(raw))
    if requeued:
        logger.warning("Re-queued %d index entries whose reservation lapsed (#23264)", requeued)
    return requeued
