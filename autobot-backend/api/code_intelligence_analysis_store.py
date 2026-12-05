# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one store behind the code-intelligence analysis routes (#18748).

``POST /analyze`` records each inline analysis here; ``GET /history``, ``GET|DELETE /analysis/{id}``,
``GET /trends`` and ``POST /compare`` read it. Redis is the system of record (declared in
``autobot_shared.store_authority``): a record is a ``string`` under ``ANALYSIS_KEY_PREFIX`` with a retention
TTL. Three auxiliary keys live beside the records, none of which an analysis id can name (they do not start with
``ANALYSIS_KEY_PREFIX``): a sorted set of ids by time bounds the window by count as well as age, a hash of
small per-record summaries lets trends avoid loading full records, and a hash of filename -> newest id gives
compare one lookup per side.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Annotated, Any

from pydantic import Field

from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.store_authority import system_of_record
from constants.ttl_constants import TTL_30_DAYS, TTL_365_DAYS

logger = get_logger(__name__)

SYSTEM_OF_RECORD = system_of_record("code_intelligence_analyses")

ANALYSIS_KEY_PREFIX = "code_intelligence:analysis:"
# Distinct from ANALYSIS_KEY_PREFIX: no record id (whatever it is) can build one of these keys.
ANALYSIS_INDEX_KEY = "code_intelligence:analysis_index"
ANALYSIS_SUMMARY_KEY = "code_intelligence:analysis_summary"
ANALYSIS_LATEST_KEY = "code_intelligence:analysis_latest"
_AUX_KEYS = (ANALYSIS_INDEX_KEY, ANALYSIS_SUMMARY_KEY, ANALYSIS_LATEST_KEY)
ANALYSIS_REDIS_DATABASE = "analytics"
# Every tunable is clamped: zero or a negative cap would store nothing, or drop every record on each save.
ANALYSIS_RETENTION_SECONDS = env_int_clamped(
    "AUTOBOT_CODE_INTEL_ANALYSIS_TTL_SECONDS", TTL_30_DAYS, min_v=60, max_v=TTL_365_DAYS
)
ANALYSIS_MAX_RECORDS = env_int_clamped("AUTOBOT_CODE_INTEL_ANALYSIS_MAX_RECORDS", 500, min_v=1, max_v=10_000)
ANALYSIS_MAX_CODE_CHARS = env_int_clamped(
    "AUTOBOT_CODE_INTEL_ANALYSIS_MAX_CODE_CHARS", 200_000, min_v=1, max_v=5_000_000
)
ANALYSIS_MAX_FILENAME_CHARS = env_int_clamped(
    "AUTOBOT_CODE_INTEL_ANALYSIS_MAX_FILENAME_CHARS", 256, min_v=1, max_v=1024
)
AnalysisFilename = Annotated[str, Field(max_length=ANALYSIS_MAX_FILENAME_CHARS)]
INLINE_FILENAME = "inline"


def _key(analysis_id: str) -> str:
    return f"{ANALYSIS_KEY_PREFIX}{analysis_id}"


def _text(value: Any) -> str:
    return value.decode("utf-8") if isinstance(value, bytes) else str(value)


def _now() -> float:
    return datetime.now(tz=timezone.utc).timestamp()


class AnalysisStoreUnavailable(RuntimeError):
    """Redis cannot be reached (for example the circuit breaker is open); routes answer 503, not 404."""


async def _redis():
    return await get_async_redis_client(database=ANALYSIS_REDIS_DATABASE)


async def _require_redis():
    redis = await _redis()
    if redis is None:
        raise AnalysisStoreUnavailable("analysis store unavailable")
    return redis


def summarize(record: dict[str, Any], score: float) -> dict[str, Any]:
    """The few fields trends and the filename lookup need, so neither loads the full record."""
    return {
        "id": record["id"],
        "filename": str(record.get("filename") or INLINE_FILENAME),
        "timestamp": str(record.get("timestamp", "")),
        "score": score,
        "quality_score": float(record.get("quality_score", 0.0)),
        "maintainability_index": float((record.get("metrics") or {}).get("maintainability_index", 0.0)),
        "issues_count": len(record.get("issues") or []),
    }


async def save_analysis(record: dict[str, Any], code: str) -> None:
    """Persist *record* (the analyze response) with the full *code*, capped.

    The analysis was already computed for the caller, so a store failure is logged and not raised: the
    caller still gets their result, and the missing history entry is visible in the log.
    """
    try:
        await _write_record(record, code)
    except Exception as exc:  # noqa: BLE001 - the caller's analysis must not fail on the history write
        logger.warning("Analysis %s not stored: %s", record.get("id"), exc)


async def save_inline_analysis(response, code: str):
    """Store the analyze *response* (a JSONResponse) with its *code*, and hand the response back unchanged."""
    await save_analysis(json.loads(response.body), code)
    return response


async def _write_record(record: dict[str, Any], code: str) -> None:
    redis = await _require_redis()
    stored = {**record, "code": code[:ANALYSIS_MAX_CODE_CHARS]}
    await redis.set(_key(record["id"]), json.dumps(stored), ex=ANALYSIS_RETENTION_SECONDS)
    await _index_record(redis, summarize(record, _now()))
    await _expire_old(redis)
    await _trim_index(redis)


async def _index_record(redis, summary: dict[str, Any]) -> None:
    """Add the id to the time index, its summary, and the filename -> newest id lookup."""
    await redis.zadd(ANALYSIS_INDEX_KEY, {summary["id"]: summary["score"]})
    await redis.hset(ANALYSIS_SUMMARY_KEY, summary["id"], json.dumps(summary))
    await redis.hset(ANALYSIS_LATEST_KEY, summary["filename"], summary["id"])
    for key in _AUX_KEYS:
        await redis.expire(key, ANALYSIS_RETENTION_SECONDS)


async def _forget(redis, ids: list[str]) -> int:
    """Drop the records for *ids* and their summaries, repointing any filename that named one; count removed."""
    if not ids:
        return 0
    raw = await redis.hmget(ANALYSIS_SUMMARY_KEY, ids)
    names = {json.loads(r).get("filename") for r in raw if r}
    removed = await redis.delete(*[_key(i) for i in ids])
    await redis.hdel(ANALYSIS_SUMMARY_KEY, *ids)
    await _repoint_latest(redis, names, set(ids))
    return int(removed)


async def _repoint_latest(redis, names: set[str | None], gone: set[str]) -> None:
    """Point each filename in *names* whose newest id is in *gone* at its next newest, or drop it."""
    stale = [n for n in names if n and _text(await redis.hget(ANALYSIS_LATEST_KEY, n) or "") in gone]
    if not stale:
        return
    summaries = [json.loads(v) for v in await redis.hvals(ANALYSIS_SUMMARY_KEY)]
    for name in stale:
        mine = [s for s in summaries if s.get("filename") == name and s["id"] not in gone]
        if mine:
            await _set_latest_unless_newer(redis, name, max(mine, key=lambda s: s["score"]), gone)
        else:
            await redis.hdel(ANALYSIS_LATEST_KEY, name)


async def _set_latest_unless_newer(redis, name: str, candidate: dict[str, Any], gone: set[str]) -> None:
    """hset *candidate* as newest for *name* unless a save made another id newer since the summaries were read.

    The current id is re-read right before the write; a concurrent save that landed one in between is kept.
    A residual window is closed by ``get_latest_for_file`` healing a dangling id.
    """
    current = _text(await redis.hget(ANALYSIS_LATEST_KEY, name) or "")
    raw = await redis.hget(ANALYSIS_SUMMARY_KEY, current) if current and current not in gone else None
    if raw and json.loads(raw)["score"] >= candidate["score"]:
        return
    await redis.hset(ANALYSIS_LATEST_KEY, name, candidate["id"])


async def _expire_old(redis) -> None:
    """Prune index, summary and filename entries whose record has aged out by TTL."""
    cutoff = _now() - ANALYSIS_RETENTION_SECONDS
    ids = [_text(i) for i in await redis.zrangebyscore(ANALYSIS_INDEX_KEY, "-inf", cutoff)]
    await _forget(redis, ids)
    await redis.zremrangebyscore(ANALYSIS_INDEX_KEY, "-inf", cutoff)


async def _trim_index(redis) -> None:
    """Drop the oldest ids beyond the count cap, and everything stored for each."""
    excess = await redis.zcard(ANALYSIS_INDEX_KEY) - ANALYSIS_MAX_RECORDS
    if excess <= 0:
        return
    old_ids = [_text(i) for i in await redis.zrange(ANALYSIS_INDEX_KEY, 0, excess - 1)]
    await _forget(redis, old_ids)
    await redis.zrem(ANALYSIS_INDEX_KEY, *old_ids)


async def _load(redis, ids: list[str]) -> list[dict[str, Any]]:
    """The records for *ids* in order from one MGET; ids whose record is gone are skipped."""
    raw = await redis.mget([_key(i) for i in ids]) if ids else []
    return [json.loads(r) for r in raw if r]


async def get_analysis(analysis_id: str) -> dict[str, Any] | None:
    """The stored record, or None when it is unknown or has aged out."""
    redis = await _require_redis()
    raw = await redis.get(_key(analysis_id))
    return json.loads(raw) if raw else None


async def get_latest_for_file(filename: str) -> dict[str, Any] | None:
    """The newest stored analysis of *filename*, or None; a latest id whose record is gone is healed."""
    redis = await _require_redis()
    latest = await redis.hget(ANALYSIS_LATEST_KEY, filename)
    if not latest:
        return None
    found = await _load(redis, [_text(latest)])
    return found[0] if found else await _heal_latest(redis, filename)


async def _heal_latest(redis, filename: str) -> dict[str, Any] | None:
    """Re-point *filename* at its newest surviving record (or drop it) after its latest id went missing."""
    summaries = [json.loads(v) for v in await redis.hvals(ANALYSIS_SUMMARY_KEY)]
    mine = sorted((s for s in summaries if s.get("filename") == filename), key=lambda s: s["score"], reverse=True)
    gone: set[str] = set()
    for summary in mine:
        found = await _load(redis, [summary["id"]])
        if found:
            await _set_latest_unless_newer(redis, filename, summary, gone)
            return found[0]
        gone.add(summary["id"])
    await redis.hdel(ANALYSIS_LATEST_KEY, filename)
    return None


async def delete_analysis(analysis_id: str) -> bool:
    """Remove a record and its index, summary and filename entries; False when there was no such record."""
    redis = await _require_redis()
    removed = await _forget(redis, [analysis_id])
    await redis.zrem(ANALYSIS_INDEX_KEY, analysis_id)
    return bool(removed)


async def _recent_ids(redis, limit: int, since: float | None) -> list[str]:
    await _expire_old(redis)
    if since is None:
        ids = await redis.zrevrange(ANALYSIS_INDEX_KEY, 0, limit - 1)
    else:
        ids = await redis.zrevrangebyscore(ANALYSIS_INDEX_KEY, "+inf", since, start=0, num=limit)
    return [_text(i) for i in ids]


async def list_analyses(limit: int, since: float | None = None) -> list[dict[str, Any]]:
    """Newest-first records, at most *limit*, optionally only those stored at or after *since* (epoch).

    An id whose record is gone is skipped.
    """
    redis = await _require_redis()
    return await _load(redis, await _recent_ids(redis, limit, since))


async def list_summaries(limit: int, since: float | None = None) -> list[dict[str, Any]]:
    """Newest-first per-record summaries (never the full records) with the same window as list_analyses."""
    redis = await _require_redis()
    ids = await _recent_ids(redis, limit, since)
    raw = await redis.hmget(ANALYSIS_SUMMARY_KEY, ids) if ids else []
    return [json.loads(r) for r in raw if r]
