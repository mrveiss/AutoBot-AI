# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The hourly Redis counters behind the tracker's error, API call and user interaction figures (#23835).

One counter per figure and hour, raised and read here only. Counting needs no tracker: building one opens its database
and starts its hourly loop, which a request must not do. The client is asked for per call and never kept: an async
client belongs to the event loop that made it (#23826).
"""

import logging
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import List

from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once, rearm_once
from autobot_shared.redis_client import RedisDatabase, get_async_redis_client
from constants.ttl_constants import TTL_24_HOURS

from .types import REDIS_METRIC_KEYS

logger = get_logger(__name__)

#: ``log_once`` key of a failed count. Every request counts, so an outage is one line, not one line per request.
_RAISE_FAILED_KEY = "raise-counters"

#: What this process has counted since it started: the "session" figures, and the fallback when Redis cannot be read.
session_counts: Counter[str] = Counter()


def hourly_key(metric: str, hours_ago: int = 0) -> str:
    """The key counting ``metric`` (a ``REDIS_METRIC_KEYS`` name) in the hour ``hours_ago`` hours back."""
    hour = (datetime.now(tz=timezone.utc) - timedelta(hours=hours_ago)).replace(minute=0, second=0, microsecond=0)
    return f"{REDIS_METRIC_KEYS[metric]}:{hour.timestamp()}"


async def counters_available() -> bool:
    """Whether a Redis client can be had for the counters right now."""
    try:
        return await get_async_redis_client(database=RedisDatabase.METRICS) is not None
    except Exception as exc:
        logger.warning("No Redis client for the metric counters: %s", type(exc).__name__)
        return False


async def raise_counters(*metrics: str) -> None:
    """Add one to this hour's counter of each metric, in one round trip. Never raises: counting is not the work."""
    session_counts.update(metrics)
    try:
        redis = await get_async_redis_client(database=RedisDatabase.METRICS)
        if redis is None:
            return
        async with redis.pipeline() as pipe:
            for key in map(hourly_key, metrics):
                pipe.incr(key)
                pipe.expire(key, TTL_24_HOURS)
            await pipe.execute()
        rearm_once(logger.name, _RAISE_FAILED_KEY)
    except Exception as exc:
        log_once(
            logger,
            logging.ERROR,
            _RAISE_FAILED_KEY,
            "Metric counters are not being raised (%s); not logged again until one succeeds",
            type(exc).__name__,
        )


async def read_counters(keys: List[str]) -> List[int] | None:
    """The value of each key, 0 for one never raised. None when Redis cannot be read, which is not a count of 0."""
    try:
        redis = await get_async_redis_client(database=RedisDatabase.METRICS)
        if redis is None:
            return None
        return [int(value or 0) for value in await redis.mget(keys)]
    except Exception as exc:
        logger.warning("Failed to read %s metric counters: %s", len(keys), type(exc).__name__)
        return None


async def count_last_24_hours(metric: str) -> int:
    """The sum of ``metric`` over the last 24 hours, or this process's own count when Redis cannot be read."""
    counts = await read_counters([hourly_key(metric, hours_ago) for hours_ago in range(24)])
    return session_counts[metric] if counts is None else sum(counts)
