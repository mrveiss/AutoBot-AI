# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Redis task/queue and progress state management for codebase indexing.

Issue #2013: Decomposed from scanner.py god module.
"""

import asyncio
import hashlib
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Tuple

from api.codebase_analytics.index_dedup import entry_key, running_task_for, unique_entries
from api.codebase_analytics.index_fence import ensure_lease
from api.codebase_analytics.index_queue_reservation import QUEUE_REDIS_KEY as _QUEUE_REDIS_KEY
from api.codebase_analytics.index_queue_reservation import (
    outstanding_reservations,
)
from api.codebase_analytics.index_queue_reservation import (  # noqa: F401 (scanner re-exports it)
    pop_queue_entry_redis as _pop_queue_entry_redis,
)
from api.codebase_analytics.index_queue_reservation import (
    requeue_lapsed,
)
from api.codebase_analytics.run_status import STATUS_FAILED, STATUS_KILLED, TERMINAL_STATUSES, RunKilled
from autobot_shared.async_compat import fire_and_forget, run_or_schedule
from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once, reset_log_once
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.redis_utils import decode_redis_value
from constants.path_constants import PATH
from constants.ttl_constants import TTL_24_HOURS

logger = get_logger(__name__)

# Redis key prefix for file hashes (used for incremental indexing)
FILE_HASH_REDIS_PREFIX = "codebase:file_hash:"

# File hash chunk size (64KB for memory efficiency)
_FILE_HASH_CHUNK_SIZE = 65536

# Redis key prefix for task state (#1179: cross-worker visibility)
_TASK_REDIS_PREFIX = "indexing_task:"
_TASK_REDIS_TTL = TTL_24_HOURS

# The Redis key of the persistent index queue (#1717) is _QUEUE_REDIS_KEY, defined with the reserved set
# it feeds in index_queue_reservation.py (#23264).

# Note: The in-memory _index_queue lives in scanner.py (the orchestrator),
# which is the single source of truth for runtime queue state.


def _compute_file_hash(file_path: Path) -> str:
    """
    Compute SHA-256 hash of a file for change detection.

    Issue #539: Used for incremental indexing to detect file changes.

    Args:
        file_path: Path to the file to hash

    Returns:
        SHA-256 hash string or empty string on error
    """
    try:
        hasher = hashlib.sha256()
        with open(file_path, "rb") as f:
            # Read in chunks for memory efficiency
            while chunk := f.read(_FILE_HASH_CHUNK_SIZE):
                hasher.update(chunk)
        return hasher.hexdigest()
    except Exception as e:
        logger.debug("Failed to compute hash for %s: %s", file_path, e)
        return ""


async def _get_stored_file_hash(redis_client, relative_path: str) -> str | None:
    """
    Get stored file hash from Redis.

    Issue #539: Retrieves previously stored hash for incremental indexing.
    """
    if not redis_client:
        return None
    try:
        key = f"{FILE_HASH_REDIS_PREFIX}{relative_path}"
        # Issue #666: Wrap blocking Redis call in asyncio.to_thread
        stored = await asyncio.to_thread(redis_client.get, key)
        return decode_redis_value(stored)
    except Exception as e:
        logger.debug("Failed to get stored hash for %s: %s", relative_path, e)
        return None


async def _store_file_hash(redis_client, relative_path: str, file_hash: str) -> None:
    """
    Store file hash in Redis.

    Issue #539: Stores hash for future incremental indexing comparisons.
    """
    if not redis_client or not file_hash:
        return
    await ensure_lease()  # #22435: a superseded run must not mark files indexed
    try:
        key = f"{FILE_HASH_REDIS_PREFIX}{relative_path}"
        # Issue #666: Wrap blocking Redis call in asyncio.to_thread
        await asyncio.to_thread(redis_client.set, key, file_hash)
    except Exception as e:
        logger.debug("Failed to store hash for %s: %s", relative_path, e)


async def _file_needs_reindex(
    file_path: Path, relative_path: str, redis_client, incremental_enabled: bool, run_in_indexing_thread
) -> Tuple[bool, str]:
    """Check by hash comparison whether a file needs re-indexing (Issue #539, core incremental logic).

    ``run_in_indexing_thread`` runs sync functions in the thread pool. Returns (needs_reindex, current_hash).
    """
    if not incremental_enabled or not redis_client:
        return True, ""

    # Issue #619: hash on the dedicated indexing thread pool while the Redis lookup runs
    current_hash, stored_hash = await asyncio.gather(
        run_in_indexing_thread(_compute_file_hash, file_path), _get_stored_file_hash(redis_client, relative_path)
    )
    if not current_hash:
        return True, ""
    return stored_hash != current_hash, current_hash


_SAVE_FAILED_KEY = "task-state-save-failed:"
# task ids whose latest save failed (#18764); dropped on recovery or when the task reaches a terminal state
_failing_saves: set[str] = set()


def _forget_save_failure(task_id: str) -> bool:
    """Forget a task's save outage so the next one warns again. True when it had one."""
    reset_log_once(logger, _SAVE_FAILED_KEY + task_id)
    had_failed = task_id in _failing_saves
    _failing_saves.discard(task_id)
    return had_failed


def _note_save_recovered(task_id: str) -> None:
    """A save succeeded: say so once if the task's saves had been failing (#18764)."""
    if _failing_saves and _forget_save_failure(task_id):
        logger.info("[Task %s] Redis task state save recovered", task_id)


# #18764: a finished record is final. One script, so no writer lands between the read and the write.
# KEYS[1] = the task record; ARGV = the new record, its TTL, then every terminal status.
_REPLACED_UNREADABLE = 2
_SAVE_UNLESS_FINISHED_LUA = """
local saved, outcome = redis.call('GET', KEYS[1]), 1
if saved then
  local ok, record = pcall(cjson.decode, saved)
  if not ok or type(record) ~= 'table' then
    outcome = 2
  else
    for i = 3, #ARGV do
      if record.status == ARGV[i] then return 0 end
    end
  end
end
redis.call('SET', KEYS[1], ARGV[1], 'EX', ARGV[2])
return outcome
"""


#: One save at a time: each serialises the state after the one before it landed, so the record never goes back.
_SAVE_ORDER = asyncio.Lock()


async def _save_task_to_redis(task_id: str, indexing_tasks: Dict) -> None:
    """Persist task state to Redis so all uvicorn workers can read it (#1179)."""
    async with _SAVE_ORDER:
        state = indexing_tasks.get(task_id)
        try:
            redis = await get_async_redis_client(database="analytics")
            if redis is None:  # no client is an outage: same path as a refused connection
                raise ConnectionError("Redis client unavailable")
            if state:
                key = f"{_TASK_REDIS_PREFIX}{task_id}"
                # #23018: the sign of life a worker reads to tell a running job from a dead one's claim.
                stamped = {**state, "updated_at": datetime.now(tz=timezone.utc).isoformat()}
                record = json.dumps(stamped, default=str)
                args = (key, record, _TASK_REDIS_TTL, *TERMINAL_STATUSES)
                if await redis.eval(_SAVE_UNLESS_FINISHED_LUA, 1, *args) == _REPLACED_UNREADABLE:
                    logger.warning("[Task %s] An unreadable task record was replaced", task_id)
                _note_save_recovered(task_id)
        except Exception as e:
            _record_save_failure(task_id, e, state)


async def adopt_saved_task(task_id: str, indexing_tasks: Dict) -> None:
    """Take the shared record over this process's copy, which stops at the initial state once a worker writes (#18764).

    Ending a job from the stale copy would reset its progress and ``started_at``. No record leaves the copy as is.
    """
    if saved := await load_task_from_redis(task_id):
        indexing_tasks[task_id] = saved


def _record_save_failure(task_id: str, error: Exception, state: Dict | None) -> None:
    """Warn once per task per outage (#18764); a terminal task's final save ends its outage record either way."""
    newly_failing = task_id not in _failing_saves  # the set outlives log_once's bounded cache, so it decides
    _failing_saves.add(task_id)
    # #18764: a lost write leaves /index/status at 0/0 while the run proceeds, so it shows at the default
    # level, once per task per outage (every progress update would otherwise repeat it).
    if newly_failing:
        log_once(
            logger,
            logging.WARNING,
            _SAVE_FAILED_KEY + task_id,
            "[Task %s] Redis task state save failed: %s",
            task_id,
            error,
        )
    if (state or {}).get("status") in TERMINAL_STATUSES:
        _forget_save_failure(task_id)  # nothing will save again, so nothing would ever clear it


async def load_task_from_redis(task_id: str, absent: Dict | None = None) -> Dict | None:
    """Task state from Redis (#1179). ``None``: it could not be read; ``absent``: Redis holds no record (#18055)."""
    try:
        redis = await get_async_redis_client(database="analytics")
        if redis:
            data = await redis.get(f"{_TASK_REDIS_PREFIX}{task_id}")
            return json.loads(data) if data else absent
    except Exception as e:
        logger.debug("[Task %s] Redis task state load failed (non-fatal): %s", task_id, e)
    return None


# =============================================================================
# Redis-backed index queue persistence (#1717)
# =============================================================================


async def _persist_queue_entry(entry: Dict) -> bool:
    """Append a queue entry to Redis list (#1717). False = it is held in this process only (Redis unavailable)."""
    try:
        redis = await get_async_redis_client(database="analytics")
        if redis:
            await redis.rpush(_QUEUE_REDIS_KEY, json.dumps(entry, default=str))
            return True
    except Exception as e:
        logger.debug("Redis queue persist failed (non-fatal): %s", e)
    return False


# One atomic filter for every removal from the shared queue: only entries of the named source go,
# whatever other workers have pushed meanwhile (#23018). ARGV[1] = source key, ARGV[2] = "all" or
# "dups" (keep the first entry of the source, drop the rest); a later entry goes by LREM from the TAIL (-1), so
# byte-identical copies keep the first one in place (a head LREM would remove it, #22435); ARGV[3] = the project
# root, the key of a rootless entry.
# The key is built by the rules of index_dedup.entry_key / source_key, the one definition this mirrors:
# `source:<source_id>` when source_id is truthy, else `path:<root_path>` (ARGV[3], the project root, when it is
# empty), formatted as Python's str() does
# (None / JSON null / missing -> 'None', integral numbers without a decimal point, booleans True/False).
_REMOVE_BY_KEY_LUA = """
local function py_truthy(v)
  if v == nil or v == cjson.null or v == false or v == 0 or v == '' then return false end
  if type(v) == 'table' then return next(v) ~= nil end
  return true
end
local function py_str(v)
  if v == nil or v == cjson.null then return 'None' end
  local t = type(v)
  if t == 'string' then return v end
  if t == 'boolean' then return v and 'True' or 'False' end
  if t == 'number' then
    -- integral floats print without '.0' (unreachable: source_id is str|None)
    if v == math.floor(v) then return string.format('%d', v) end
    return tostring(v)
  end
  return ''
end
local function entry_key(e)
  if py_truthy(e.source_id) then return 'source:' .. py_str(e.source_id) end
  if py_truthy(e.root_path) then return 'path:' .. py_str(e.root_path) end
  return 'path:' .. ARGV[3]
end
local removed, seen = 0, false
for _, raw in ipairs(redis.call('LRANGE', KEYS[1], 0, -1)) do
  local ok, e = pcall(cjson.decode, raw)
  if ok and type(e) == 'table' and entry_key(e) == ARGV[1] then
    if ARGV[2] == 'all' or seen then removed = removed + redis.call('LREM', KEYS[1], -1, raw) end
    seen = true
  end
end
return removed
"""


async def _queue_entry_in_redis(entry: Dict) -> bool | None:
    """Whether the shared queue still holds this entry, by value: None = Redis could not be asked."""
    try:
        redis = await get_async_redis_client(database="analytics")
        if redis:
            items = await redis.lrange(_QUEUE_REDIS_KEY, 0, -1)
            return json.dumps(entry, default=str) in [decode_redis_value(i) for i in items]
    except Exception as e:
        logger.warning("Redis queue membership check failed: %s", e)
    return None


async def _remove_queue_key_redis(key: str, keep_first: bool = False) -> None:
    """Remove the entries of one source key from the Redis queue, atomically; others are untouched (#23018)."""
    try:
        redis = await get_async_redis_client(database="analytics")
        if redis:
            await redis.eval(
                _REMOVE_BY_KEY_LUA, 1, _QUEUE_REDIS_KEY, key, "dups" if keep_first else "all", str(PATH.PROJECT_ROOT)
            )
    except Exception as e:
        logger.debug("Redis queue remove failed (non-fatal): %s", e)


async def _remove_queue_entries_redis(source_id: str) -> None:
    """Remove all Redis queue entries matching *source_id* (#1717)."""
    await _remove_queue_key_redis(f"source:{source_id}")


async def _load_queue_from_redis() -> List[Dict]:
    """Load all queued entries from Redis (#1717: startup recovery)."""
    try:
        redis = await get_async_redis_client(database="analytics")
        if not redis:
            return []
        raw_items = await redis.lrange(_QUEUE_REDIS_KEY, 0, -1)
        return [json.loads(item) for item in raw_items]
    except Exception as e:
        logger.debug("Redis queue load failed (non-fatal): %s", e)
        return []


async def _append_recovered(tasks_lock: asyncio.Lock, raw: List[Dict], index_queue) -> tuple[List[Dict], set[str]]:
    """Append the entries recovery keeps to the queue: (those entries, the keys already queued here before it)."""
    kept = []
    async with tasks_lock:
        local_keys = {entry_key(e) for e in index_queue}  # queued here since startup: recovery must not append twice
        for entry in unique_entries(raw, running_keys=list(local_keys)):
            if await running_task_for(entry_key(entry)):
                continue
            kept.append(entry)
            index_queue.append(entry)
    return kept, local_keys


async def recover_index_queue_into(tasks_lock: asyncio.Lock, index_queue) -> int:
    """Restore in-memory queue from Redis on startup (#1717).

    One entry per source: duplicates, and entries for a source already running, are
    dropped from memory and from Redis (#22435).

    Args:
        tasks_lock: The asyncio lock protecting index_queue
        index_queue: The deque to populate with recovered entries

    Returns the number of recovered entries.
    """
    await requeue_lapsed()
    if await outstanding_reservations():  # a worker may have died holding the last one: nothing else would look
        from .endpoints.indexing import arm_drain_retry  # noqa: PLC0415 (indexing imports this module)

        arm_drain_retry()
    raw = await _load_queue_from_redis()
    if not raw:
        return 0
    kept, local_keys = await _append_recovered(tasks_lock, raw, index_queue)
    kept_keys = {entry_key(e) for e in kept} | local_keys  # a locally queued source keeps its durable copy too
    # One atomic filter per source, by position: a source recovery kept keeps its FIRST entry in Redis too (a
    # by-value LREM from the head would remove that one when the copies are byte-identical, #22435); a source
    # it dropped loses every entry. An entry of another source, queued since the snapshot, is untouched.
    for key in {entry_key(e) for e in raw}:
        await _remove_queue_key_redis(key, keep_first=key in kept_keys)
    logger.info("Recovered %d queued indexing jobs from Redis (%d dropped, #1717)", len(kept), len(raw) - len(kept))
    return len(kept)


def _initial_progress() -> Dict:
    """Progress block of a task that has only just started."""
    progress = {"current": 0, "total": 0, "percent": 0}
    return {**progress, "current_file": "Initializing...", "operation": "Starting indexing"}


def _initial_batches(batch_size: int, parallel_batches: int) -> Dict:
    """Batch counters for a new task; #539: the configured batch size and parallelism."""
    return {
        "total_batches": 0,
        "completed_batches": 0,
        "current_batch": 0,
        "batch_size": batch_size,
        "parallel_batches": parallel_batches,
        "items_per_batch": [],
    }


def _initial_phases() -> Dict:
    """Phase tracking for a new task: init is running, the rest pending."""
    return {
        "current_phase": "init",
        "phases_completed": [],
        "phase_list": [
            {"id": "init", "name": "Initialization", "status": "running"},
            {"id": "scan", "name": "Scanning Files", "status": "pending"},
            {"id": "prepare", "name": "Preparing Data", "status": "pending"},
            {"id": "store", "name": "Storing to ChromaDB", "status": "pending"},
            {"id": "finalize", "name": "Finalizing", "status": "pending"},
        ],
    }


def _initial_stats() -> Dict:
    """Zeroed counters for a new task."""
    return {
        "files_scanned": 0,
        "files_skipped": 0,  # Issue #539: incremental indexing stat
        "problems_found": 0,
        "functions_found": 0,
        "classes_found": 0,
        "items_stored": 0,
    }


def _create_initial_task_state(chromadb_batch_size: int, parallel_batch_count: int, incremental_enabled: bool) -> Dict:
    """Create the initial task state (Issue #281); #539: configurable batch size, parallelism, incremental mode."""
    return {
        "status": "running",
        "progress": _initial_progress(),
        "phases": _initial_phases(),
        "batches": _initial_batches(chromadb_batch_size, parallel_batch_count),
        "stats": _initial_stats(),
        "config": {  # Issue #539: expose indexing configuration
            "batch_size": chromadb_batch_size,
            "parallel_batches": parallel_batch_count,
            "incremental_enabled": incremental_enabled,
        },
        "result": None,
        "error": None,
        "started_at": datetime.now(tz=timezone.utc).isoformat(),
    }


def _update_task_phase(task_id: str, phase_id: str, status: str, indexing_tasks: Dict) -> None:
    """
    Update phase status and track completion in task state.

    Issue #398: Extracted from do_indexing_with_progress inline helper.
    """
    phases = indexing_tasks[task_id]["phases"]
    phases["current_phase"] = phase_id
    for phase in phases["phase_list"]:
        if phase["id"] == phase_id:
            phase["status"] = status
            if status == "completed" and phase_id not in phases["phases_completed"]:
                phases["phases_completed"].append(phase_id)
            break


def _update_task_batch_info(
    task_id: str,
    current_batch: int,
    total_batches: int,
    indexing_tasks: Dict,
    items_in_batch: int = 0,
) -> None:
    """
    Update batch progress tracking for indexing task.

    Issue #398: Extracted from do_indexing_with_progress inline helper.
    """
    batches = indexing_tasks[task_id]["batches"]
    batches["current_batch"] = current_batch
    batches["total_batches"] = total_batches
    if items_in_batch > 0 and current_batch > len(batches["items_per_batch"]):
        batches["items_per_batch"].append(items_in_batch)


def _update_task_stats(task_id: str, indexing_tasks: Dict, **kwargs) -> None:
    """
    Update task statistics with provided key-value pairs.

    Issue #398: Extracted from do_indexing_with_progress inline helper.
    """
    for key, value in kwargs.items():
        if key in indexing_tasks[task_id]["stats"]:
            indexing_tasks[task_id]["stats"][key] = value


async def _invalidate_quality_cache() -> None:
    """Invalidate code_quality:latest* Redis keys after a scan changes ChromaDB.

    Issue #6669: The Code Quality Dashboard caches calculated metrics in Redis
    for 5 minutes (analytics_quality.py:130). Without invalidation, the
    dashboard serves pre-scan results until that TTL elapses. We use a
    pattern-delete so both the global ``code_quality:latest`` key and any
    per-source ``code_quality:latest:{source_root}`` variants are cleared.
    """
    try:
        redis = await get_async_redis_client(database="analytics")
        if not redis:
            return
        keys = await redis.keys("code_quality:latest*")
        if keys:
            await redis.delete(*keys)
            logger.info("Invalidated %d quality cache key(s) after scan", len(keys))
    except Exception as exc:
        logger.warning("Quality cache invalidation failed: %s", exc)


def _mark_task_completed(
    task_id: str, analysis_results: Dict, hardcodes_stored: int, storage_type: str, indexing_tasks: Dict
) -> None:
    """Mark the task completed with results (#398); #6669: drop the Code Quality Dashboard's cached scan output."""
    task = indexing_tasks[task_id]
    task["status"] = "completed"
    total_files = analysis_results["stats"]["total_files"]
    task["result"] = {
        "status": "success",
        "message": f"Indexed {total_files} files, found {hardcodes_stored} hardcodes using {storage_type} storage",
        "stats": analysis_results["stats"],
        "hardcodes_count": hardcodes_stored,
        "storage_type": storage_type,
        "timestamp": datetime.now(tz=timezone.utc).isoformat(),
    }
    task["completed_at"] = datetime.now(tz=timezone.utc).isoformat()
    # Fire-and-forget cache invalidation; safe in any running-loop context
    try:
        asyncio.get_running_loop()
        fire_and_forget(_invalidate_quality_cache(), name="quality-cache-invalidate")
    except RuntimeError:
        # No running loop (called from a sync context); run a one-shot
        run_or_schedule(_invalidate_quality_cache())


def _mark_task_failed(task_id: str, error: Exception, indexing_tasks: Dict) -> None:
    """
    Mark indexing task as failed with error.

    Issue #398: Extracted from do_indexing_with_progress.
    """
    # #21003: a killed worker is "killed", not a generic failure.
    killed = isinstance(error, RunKilled)
    indexing_tasks[task_id]["status"] = STATUS_KILLED if killed else STATUS_FAILED
    # #21416 (CWE-209): the record is served to clients by /index/status and /index/current,
    # so it carries the failure class only; the full text goes to the log.
    logger.error("[Task %s] Indexing failed: %s", task_id, error, exc_info=error)
    indexing_tasks[task_id]["error"] = (
        "indexing worker was killed" if killed else f"indexing failed ({type(error).__name__})"
    )
    indexing_tasks[task_id]["failed_at"] = datetime.now(tz=timezone.utc).isoformat()


def _set_task_progress(task: Dict, operation: str, current: int, total: int, current_file: str) -> int:
    """Store the progress block on the task and return the percentage."""
    percent = int((current / total * 100)) if total > 0 else 0
    task["progress"] = {
        "current": current,
        "total": total,
        "percent": percent,
        "current_file": current_file,
        "operation": operation,
    }
    return percent


def _create_progress_updater(task_id: str, update_phase, update_batch_info, indexing_tasks: Dict, save_task_to_redis):
    """Create the progress callback for a task (Issue #398).

    update_phase / update_batch_info update the task; save_task_to_redis is an async callable persisting its state.
    """

    async def update_progress(
        operation: str, current: int, total: int, current_file: str, phase: str = None, batch_info: dict = None
    ):
        percent = _set_task_progress(indexing_tasks[task_id], operation, current, total, current_file)
        if phase:
            update_phase(phase, "running")
        if batch_info:
            update_batch_info(batch_info.get("current", 0), batch_info.get("total", 0), batch_info.get("items", 0))
        logger.debug("[Task %s] Progress: %s - %s/%s (%s%)", task_id, operation, current, total, percent)
        # #1179: Persist state to Redis so other workers can read it
        await save_task_to_redis(task_id)

    return update_progress
