# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one store behind the code-intelligence analysis routes (#18748).

``POST /analyze`` records each inline analysis here; ``GET /history``, ``GET|DELETE /analysis/{id}``,
``GET /trends`` and ``POST /compare`` read it. Redis is the system of record (declared in
``autobot_shared.store_authority``): a record is a ``string`` under ``ANALYSIS_KEY_PREFIX`` with a retention
TTL, and a sorted set indexes the ids by time so the window is bounded by count as well as age.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from autobot_shared.env_utils import env_int
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.store_authority import system_of_record
from constants.ttl_constants import TTL_30_DAYS

logger = get_logger(__name__)

SYSTEM_OF_RECORD = system_of_record("code_intelligence_analyses")

ANALYSIS_KEY_PREFIX = "code_intelligence:analysis:"
ANALYSIS_INDEX_KEY = "code_intelligence:analysis:index"
ANALYSIS_REDIS_DATABASE = "analytics"
ANALYSIS_RETENTION_SECONDS = env_int("AUTOBOT_CODE_INTEL_ANALYSIS_TTL_SECONDS", TTL_30_DAYS)
ANALYSIS_MAX_RECORDS = env_int("AUTOBOT_CODE_INTEL_ANALYSIS_MAX_RECORDS", 500)
ANALYSIS_MAX_CODE_CHARS = env_int("AUTOBOT_CODE_INTEL_ANALYSIS_MAX_CODE_CHARS", 200_000)


def _key(analysis_id: str) -> str:
    return f"{ANALYSIS_KEY_PREFIX}{analysis_id}"


def _text(value: Any) -> str:
    return value.decode("utf-8") if isinstance(value, bytes) else str(value)


async def _redis():
    return await get_async_redis_client(database=ANALYSIS_REDIS_DATABASE)


async def save_analysis(record: dict[str, Any], code: str) -> None:
    """Persist *record* (the analyze response) with the full *code*, capped.

    The analysis was already computed for the caller, so a store failure is logged and not raised: the
    caller still gets their result, and the missing history entry is visible in the log.
    """
    try:
        await _write_record(record, code)
    except Exception as exc:  # noqa: BLE001 - the caller's analysis must not fail on the history write
        logger.warning("Analysis %s not stored: %s", record.get("id"), exc)


async def _write_record(record: dict[str, Any], code: str) -> None:
    redis = await _redis()
    if redis is None:
        logger.warning("Analysis %s not stored: Redis unavailable", record.get("id"))
        return
    stored = {**record, "code": code[:ANALYSIS_MAX_CODE_CHARS]}
    score = datetime.now(tz=timezone.utc).timestamp()
    await redis.set(_key(record["id"]), json.dumps(stored), ex=ANALYSIS_RETENTION_SECONDS)
    await redis.zadd(ANALYSIS_INDEX_KEY, {record["id"]: score})
    await _trim_index(redis)


async def _trim_index(redis) -> None:
    """Drop the oldest ids beyond the count cap, and the record each one points at."""
    excess = await redis.zcard(ANALYSIS_INDEX_KEY) - ANALYSIS_MAX_RECORDS
    if excess <= 0:
        return
    for old_id in await redis.zrange(ANALYSIS_INDEX_KEY, 0, excess - 1):
        await redis.delete(_key(_text(old_id)))
        await redis.zrem(ANALYSIS_INDEX_KEY, old_id)


async def get_analysis(analysis_id: str) -> dict[str, Any] | None:
    """The stored record, or None when it is unknown or has aged out."""
    redis = await _redis()
    raw = await redis.get(_key(analysis_id)) if redis is not None else None
    return json.loads(raw) if raw else None


async def delete_analysis(analysis_id: str) -> bool:
    """Remove a record and its index entry; False when there was no such record."""
    redis = await _redis()
    if redis is None:
        return False
    removed = await redis.delete(_key(analysis_id))
    await redis.zrem(ANALYSIS_INDEX_KEY, analysis_id)
    return bool(removed)


async def list_analyses(limit: int = 50, since: float | None = None) -> list[dict[str, Any]]:
    """Newest-first records, at most *limit*, optionally only those stored at or after *since* (epoch)."""
    redis = await _redis()
    if redis is None:
        return []
    if since is None:
        ids = await redis.zrevrange(ANALYSIS_INDEX_KEY, 0, limit - 1)
    else:
        ids = await redis.zrevrangebyscore(ANALYSIS_INDEX_KEY, "+inf", since, start=0, num=limit)
    records = [await get_analysis(_text(i)) for i in ids]
    return [r for r in records if r is not None]
