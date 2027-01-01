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

from autobot_shared.async_compat import fire_and_forget
from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.redis_utils import decode_redis_value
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
# Select-and-remove in one server-side step, so a concurrent delete cannot shift which ids are chosen.
_TRIM_LUA = """
local excess = redis.call('ZCARD', KEYS[1]) - tonumber(ARGV[1])
if excess <= 0 then return {} end
local ids = redis.call('ZRANGE', KEYS[1], 0, excess - 1)
redis.call('ZREMRANGEBYRANK', KEYS[1], 0, excess - 1)
return ids
"""
_EXPIRE_LUA = """
local ids = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', ARGV[1])
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', ARGV[1])
return ids
"""
# Drop a filename's latest pointer only while it still names one of the ids ARGV[2..] (a dangling or removed id):
# a save that moved the pointer in between keeps it.
_DROP_LATEST_LUA = """
local current = redis.call('HGET', KEYS[1], ARGV[1])
if not current then return 0 end
for i = 2, #ARGV do
  if current == ARGV[i] then return redis.call('HDEL', KEYS[1], ARGV[1]) end
end
return 0
"""
ANALYSIS_REDIS_DATABASE = "analytics"
# Every tunable is clamped: zero or a negative cap would store nothing, or drop every record on each save.
ANALYSIS_RETENTION_SECONDS = env_int_clamped(
    "AUTOBOT_CODE_INTEL_ANALYSIS_TTL_SECONDS", TTL_30_DAYS, min_v=60, max_v=TTL_365_DAYS
)
ANALYSIS_MAX_RECORDS = env_int_clamped("AUTOBOT_CODE_INTEL_ANALYSIS_MAX_RECORDS", 500, min_v=1, max_v=10_000)
ANALYSIS_MAX_CODE_CHARS = env_int_clamped(
    "AUTOBOT_CODE_INTEL_ANALYSIS_MAX_CODE_CHARS", 200_000, min_v=1, max_v=5_000_000
)
# An analysis sent without a filename is stored (and compared) as INLINE_FILENAME, so the cap can never be below it.
INLINE_FILENAME = "inline"
ANALYSIS_MAX_FILENAME_CHARS = env_int_clamped(
    "AUTOBOT_CODE_INTEL_ANALYSIS_MAX_FILENAME_CHARS", 256, min_v=len(INLINE_FILENAME), max_v=1024
)
AnalysisFilename = Annotated[str, Field(max_length=ANALYSIS_MAX_FILENAME_CHARS)]
# The lookup identity of an analysis sent without a filename. A named analysis is always ``file:<name>``, so no
# real filename (not even one called ``inline``) can take this one (#22784).
UNNAMED_LOOKUP = "unnamed"


def analysis_lookup_key(filename: str | None) -> str:
    """The filename -> newest id lookup identity: ``file:<name>`` for a named analysis, ``unnamed`` for none."""
    return f"file:{filename}" if filename else UNNAMED_LOOKUP


def is_named(record_or_summary: dict[str, Any]) -> bool:
    """Whether the caller supplied the filename; records stored without the flag are named unless ``inline``."""
    if "named" in record_or_summary:
        return bool(record_or_summary["named"])
    return str(record_or_summary.get("filename") or INLINE_FILENAME) != INLINE_FILENAME


def _key(analysis_id: str) -> str:
    return f"{ANALYSIS_KEY_PREFIX}{analysis_id}"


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
    filename = str(record.get("filename") or INLINE_FILENAME)
    named = is_named(record)
    return {
        "id": record["id"],
        "filename": filename,
        "named": named,
        "lookup": analysis_lookup_key(filename if named else None),
        "language": str(record.get("language") or "python"),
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


async def save_inline_analysis(response, code: str, named: bool | None = None):
    """Schedule the store of the analyze *response* (a JSONResponse) and hand the response back unchanged.

    *named* is whether the caller supplied a filename: the response's ``filename`` is ``inline`` when they did
    not, which is a display label and must not become the identity of the record.

    The write is retained and its failure logged by ``fire_and_forget``; it is not awaited, because an
    unreachable store retries with backoff for far longer than the caller's own deadline.
    """
    record = json.loads(response.body)
    if named is not None:
        record["named"] = named
    fire_and_forget(save_analysis(record, code), name="code-intel-analysis-save")
    return response


async def _write_record(record: dict[str, Any], code: str) -> None:
    redis = await _require_redis()
    stored = {**record, "code": code[:ANALYSIS_MAX_CODE_CHARS]}
    # One MULTI/EXEC: the record is never stored without its index entries, and the count cap is enforced in
    # the same step, so a failure after publication cannot leave the index over the cap.
    async with redis.pipeline(transaction=True) as pipe:
        pipe.set(_key(record["id"]), json.dumps(stored), ex=ANALYSIS_RETENTION_SECONDS)
        _queue_index(pipe, summarize(record, _now()))
        pipe.eval(_TRIM_LUA, 1, ANALYSIS_INDEX_KEY, ANALYSIS_MAX_RECORDS)
        trimmed = (await pipe.execute())[-1]
    await _forget(redis, [decode_redis_value(i) or "" for i in trimmed])
    await _expire_old(redis)


def _queue_index(pipe, summary: dict[str, Any]) -> None:
    """Queue the id in the time index, its summary, and the filename -> newest id lookup."""
    pipe.zadd(ANALYSIS_INDEX_KEY, {summary["id"]: summary["score"]})
    pipe.hset(ANALYSIS_SUMMARY_KEY, summary["id"], json.dumps(summary))
    pipe.hset(ANALYSIS_LATEST_KEY, summary["lookup"], summary["id"])
    for key in _AUX_KEYS:
        pipe.expire(key, ANALYSIS_RETENTION_SECONDS)


async def _forget(redis, ids: list[str]) -> int:
    """Drop the records and summaries for *ids*, repointing any filename that named one; count of ids that had
    a record or a summary (so a retry that only finishes an interrupted removal still counts)."""
    if not ids:
        return 0
    raw = await redis.hmget(ANALYSIS_SUMMARY_KEY, ids)
    names = {json.loads(r).get("lookup") for r in raw if r}
    removed = await redis.delete(*[_key(i) for i in ids])
    dropped = await redis.hdel(ANALYSIS_SUMMARY_KEY, *ids)
    await _repoint_latest(redis, names, set(ids))
    return max(int(removed), int(dropped or 0))


async def _repoint_latest(redis, names: set[str | None], gone: set[str]) -> None:
    """Point each filename in *names* whose newest id is in *gone* at its next newest, or drop it."""
    named = [name for name in names if name]
    newest = await redis.hmget(ANALYSIS_LATEST_KEY, named) if named else []
    stale = [name for name, value in zip(named, newest) if decode_redis_value(value) in gone]
    if not stale:
        return
    summaries = [json.loads(v) for v in await redis.hvals(ANALYSIS_SUMMARY_KEY)]
    for name in stale:
        mine = [s for s in summaries if s.get("lookup") == name and s["id"] not in gone]
        if mine:
            await _set_latest_unless_newer(redis, name, max(mine, key=lambda s: s["score"]), gone)
        else:
            await _drop_latest_if(redis, name, gone)


async def _drop_latest_if(redis, name: str, ids: set[str]) -> None:
    """Remove *name*'s latest pointer only while it still names one of *ids*, atomically."""
    await redis.eval(_DROP_LATEST_LUA, 1, ANALYSIS_LATEST_KEY, name, *ids)


async def _set_latest_unless_newer(redis, name: str, candidate: dict[str, Any], gone: set[str]) -> None:
    """hset *candidate* as newest for *name* unless a save made another id newer since the summaries were read.

    The current id is re-read right before the write; a concurrent save that landed one in between is kept.
    A residual window is closed by ``get_latest_for_file`` healing a dangling id.
    """
    current = decode_redis_value(await redis.hget(ANALYSIS_LATEST_KEY, name)) or ""
    raw = await redis.hget(ANALYSIS_SUMMARY_KEY, current) if current and current not in gone else None
    if raw and json.loads(raw)["score"] >= candidate["score"]:
        return
    await redis.hset(ANALYSIS_LATEST_KEY, name, candidate["id"])


async def _expire_old(redis) -> None:
    """Prune index, summary and filename entries whose record has aged out by TTL."""
    cutoff = _now() - ANALYSIS_RETENTION_SECONDS
    ids = [decode_redis_value(i) or "" for i in await redis.eval(_EXPIRE_LUA, 1, ANALYSIS_INDEX_KEY, cutoff)]
    await _forget(redis, ids)


async def _trim_index(redis) -> None:
    """Drop the oldest ids beyond the count cap, and everything stored for each."""
    trimmed = await redis.eval(_TRIM_LUA, 1, ANALYSIS_INDEX_KEY, ANALYSIS_MAX_RECORDS)
    old_ids = [decode_redis_value(i) or "" for i in trimmed]
    await _forget(redis, old_ids)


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
    """The newest stored analysis of the named file *filename*, or None.

    ``inline`` is the label history shows for an analysis sent without a filename, so when no file of that real
    name is stored it resolves to the newest unnamed one. A named ``inline`` always wins over the unnamed ones.
    """
    redis = await _require_redis()
    found = await _latest_by_lookup(redis, analysis_lookup_key(filename))
    if found is None and filename == INLINE_FILENAME:
        found = await _latest_by_lookup(redis, UNNAMED_LOOKUP)
    return found


async def _latest_by_lookup(redis, lookup: str) -> dict[str, Any] | None:
    """The newest record behind *lookup*; a latest id whose record is gone is healed."""
    latest = await redis.hget(ANALYSIS_LATEST_KEY, lookup)
    if not latest:
        return None
    dangling = decode_redis_value(latest) or ""
    found = await _load(redis, [dangling])
    return found[0] if found else await _heal_latest(redis, lookup, dangling)


async def _heal_latest(redis, lookup: str, dangling: str) -> dict[str, Any] | None:
    """Re-point *lookup* at its newest surviving record after its latest id (*dangling*) went missing.

    With none left the pointer is dropped, but only while it still names a missing id: a save that landed
    since the summaries were read keeps its own.
    """
    summaries = [json.loads(v) for v in await redis.hvals(ANALYSIS_SUMMARY_KEY)]
    mine = sorted((s for s in summaries if s.get("lookup") == lookup), key=lambda s: s["score"], reverse=True)
    gone: set[str] = {dangling}
    for summary in mine:
        found = await _load(redis, [summary["id"]])
        if found:
            await _set_latest_unless_newer(redis, lookup, summary, gone)
            return found[0]
        gone.add(summary["id"])
    await _drop_latest_if(redis, lookup, gone)
    return None


async def delete_analysis(analysis_id: str) -> bool:
    """Remove a record and its index, summary and filename entries; False when there was no such record.

    A record whose payload has expired but which still has a summary or index entry returns True (the delete
    is a cleanup, so the route answers 200), while ``GET /analysis/{id}`` answers 404 for it.
    """
    redis = await _require_redis()
    removed = await _forget(redis, [analysis_id])
    unindexed = await redis.zrem(ANALYSIS_INDEX_KEY, analysis_id)
    # Any trace removed counts: a retry after an interrupted delete finishes it and succeeds, not 404.
    return bool(removed or unindexed)


async def _recent_ids(redis, limit: int, since: float | None) -> list[str]:
    await _expire_old(redis)
    await _trim_index(redis)  # also finishes a trim a lowered cap (or an interrupted cleanup) left behind
    if since is None:
        ids = await redis.zrevrange(ANALYSIS_INDEX_KEY, 0, limit - 1)
    else:
        ids = await redis.zrevrangebyscore(ANALYSIS_INDEX_KEY, "+inf", since, start=0, num=limit)
    return [decode_redis_value(i) or "" for i in ids]


async def list_summaries(limit: int, since: float | None = None) -> list[dict[str, Any]]:
    """Newest-first per-record summaries (never the snippet bodies) within the newest *limit* ids.

    A summary whose record is gone (expired, or evicted under a maxmemory policy) is skipped, so history and
    trends agree on what exists, and its index and summary entries are removed in the same read so the next
    page is full instead of staying short until the TTL.
    """
    redis = await _require_redis()
    ids = await _recent_ids(redis, limit, since)
    raw = await redis.hmget(ANALYSIS_SUMMARY_KEY, ids) if ids else []
    present = await _present(redis, ids)
    orphans = [i for i, here in zip(ids, present) if not here]
    if orphans:
        await _forget(redis, orphans)
        await redis.zrem(ANALYSIS_INDEX_KEY, *orphans)
    return [json.loads(r) for r, here in zip(raw, present) if r and here]


async def _present(redis, ids: list[str]) -> list[bool]:
    """Whether each id's record still exists (EXISTS per id in one pipeline; no payload is read)."""
    if not ids:
        return []
    async with redis.pipeline(transaction=False) as pipe:
        for analysis_id in ids:
            pipe.exists(_key(analysis_id))
        return [bool(n) for n in await pipe.execute()]
