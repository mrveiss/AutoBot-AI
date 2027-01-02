# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Codebase scanning and indexing orchestrator.

Issue #2013: Decomposed from 3352-line god module into focused sub-modules.
Issue #2364: Further decomposed — executor, file pipeline, subprocess runner,
             and indexing phases each live in their own module.

This file is the orchestrator — it wires the sub-modules together and
re-exports all public symbols for backward compatibility.

Sub-module responsibilities
---------------------------
- indexing_executor    — dedicated thread pool + async runner
- file_pipeline        — per-file analysis dispatch + iteration
- indexing_phases      — ChromaDB init / scan / batch-store phases
- subprocess_runner    — isolated subprocess launch + watchdog
- progress_tracker     — Redis-backed task state and queue persistence
- file_analyzer        — parallel file-analysis worker
- chromadb_storage     — ChromaDB and Redis storage helpers
- stats_aggregation    — result aggregation utilities
- file_counter         — file discovery and stats logging
"""

import asyncio
import threading
from collections import deque
from functools import partial
from pathlib import Path
from typing import Callable, Dict, List, Tuple

from fastapi import HTTPException

from autobot_shared.async_compat import fire_and_forget
from autobot_shared.env_utils import blank_to_none
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config
from constants.path_constants import PATH
from type_defs.common import Metadata

from .bug_prediction_scope import begin_scan as _begin_bug_prediction_scan
from .bug_prediction_scope import end_scan as _end_bug_prediction_scan
from .chromadb_storage import _recreate_chromadb_collection  # noqa: F401
from .chromadb_storage import (
    CHROMADB_BATCH_SIZE,
    INCREMENTAL_INDEXING_ENABLED,
    PARALLEL_BATCH_COUNT,
    _verify_chromadb_storage,
)
from .collection_retirement import (
    purge_if_source_deleted,
    retire_superseded,
    switch_to_run_generation,
)
from .file_analyzer import _determine_analyzer_type  # noqa: F401
from .file_analyzer import _enrich_items_with_metadata  # noqa: F401
from .file_analyzer import (  # noqa: F401
    PARALLEL_FILE_CONCURRENCY,
    PARALLEL_MODE_ENABLED,
)
from .file_analyzer import _analyze_single_file as _fa_analyze_single_file
from .file_analyzer import _process_files_parallel as _fa_process_files_parallel
from .file_counter import (
    _gather_scannable_files,
    _log_incremental_stats,
)
from .file_pipeline import _iterate_and_process_files
from .index_fence import IndexLeaseLost, IndexLeaseUnverifiable, bind_run, ensure_lease
from .indexing_executor import _get_indexing_executor  # noqa: F401
from .indexing_executor import _run_in_indexing_thread
from .indexing_phases import _create_progress_updater as _ip_create_progress_updater
from .indexing_phases import _run_indexing_phases as _ip_run_indexing_phases
from .progress_tracker import _persist_queue_entry  # noqa: F401
from .progress_tracker import _pop_queue_entry_redis  # noqa: F401
from .progress_tracker import _remove_queue_entries_redis  # noqa: F401
from .progress_tracker import (
    _create_initial_task_state,
    _file_needs_reindex,
)
from .progress_tracker import _mark_task_completed as _pt_mark_completed
from .progress_tracker import _mark_task_failed as _pt_mark_failed
from .progress_tracker import _save_task_to_redis as _pt_save_task_to_redis
from .progress_tracker import (
    _store_file_hash,
)
from .progress_tracker import _update_task_batch_info as _pt_update_task_batch_info
from .progress_tracker import _update_task_phase as _pt_update_task_phase
from .progress_tracker import _update_task_stats as _pt_update_task_stats
from .progress_tracker import (
    load_task_from_redis,
)
from .run_status import STATUS_CANCELLED, STATUS_COMPLETED, STATUS_FAILED, record_run_finished
from .stats_aggregation import _aggregate_from_file_result  # noqa: F401
from .stats_aggregation import (  # noqa: F401
    _aggregate_all_results,
    _calculate_analysis_statistics,
    _create_empty_analysis_results,
)
from .storage import get_redis_connection
from .subprocess_runner import _run_indexing_subprocess as _sr_run_indexing_subprocess
from .types import FileAnalysisResult
from .write_tally import RowsNotStored, require_every_row_stored, start_write_tally

logger = get_logger(__name__)

# =============================================================================
# File processing configuration (Issue #659)
# Controls progress update frequency during scanning (every N/5 files)
# Default: 50, Range: 1-100
# =============================================================================
try:
    _parallel_files = int(blank_to_none(config.codebase_scan_parallel_files) or 50)
    PARALLEL_FILE_PROCESSING = max(1, min(_parallel_files, 100))
except ValueError:
    logger.warning("Invalid CODEBASE_SCAN_PARALLEL_FILES, using default 50")
    PARALLEL_FILE_PROCESSING = 50

# =============================================================================
# Global mutable state
# =============================================================================

# In-memory storage fallback
_in_memory_storage = {}

# Global storage for indexing task progress
indexing_tasks: Dict[str, Metadata] = {}

# Store active task references
_active_tasks: Dict[str, asyncio.Task] = {}

# Global lock to prevent concurrent indexing
_indexing_lock = asyncio.Lock()

# Lock for protecting indexing_tasks and _active_tasks
_tasks_lock = asyncio.Lock()

# Threading lock for synchronous callbacks
_tasks_sync_lock = threading.Lock()

# The running job id lives in endpoints/indexing.py (current_indexing_task_id); a copy here went stale (#23018).

# FIFO queue of pending indexing jobs (#1133)
# Each item: {"source_id": str, "root_path": str, "queued_at": str, "requested_by": str}
_index_queue: deque = deque()

# Note: Redis constants (_TASK_REDIS_PREFIX, _TASK_REDIS_TTL, _QUEUE_REDIS_KEY)
# are defined in progress_tracker.py as the single source of truth.


# =============================================================================
# Bound wrappers — bind module-level state to progress_tracker functions
# =============================================================================


async def _save_task_to_redis_bound(task_id: str) -> None:
    """Persist task state to Redis — bound to module-level indexing_tasks."""
    await _pt_save_task_to_redis(task_id, indexing_tasks)


async def _load_task_from_redis_bound(task_id: str) -> Dict | None:
    """Load task from Redis (re-exported for convenience)."""
    return await load_task_from_redis(task_id)


def _update_task_phase_bound(task_id: str, phase_id: str, status: str) -> None:
    """Update task phase — bound to module-level indexing_tasks."""
    phases = indexing_tasks[task_id]["phases"]
    before = (phases.get("current_phase"), len(phases.get("phases_completed") or []))
    _pt_update_task_phase(task_id, phase_id, status, indexing_tasks)
    if (phases.get("current_phase"), len(phases.get("phases_completed") or [])) != before:
        # #18055: the supervisor reads Redis, so a phase change it cannot see is no sign of life.
        fire_and_forget(_save_task_to_redis_bound(task_id), name="codebase-index-phase-save")


def _update_task_batch_info_bound(
    task_id: str, current_batch: int, total_batches: int, items_in_batch: int = 0
) -> None:
    """Update task batch info — bound to module-level indexing_tasks."""
    _pt_update_task_batch_info(task_id, current_batch, total_batches, indexing_tasks, items_in_batch)


def _update_task_stats_bound(task_id: str, **kwargs) -> None:
    """Update task stats — bound to module-level indexing_tasks."""
    _pt_update_task_stats(task_id, indexing_tasks, **kwargs)


def _mark_task_completed_bound(task_id: str, analysis_results: Dict, hardcodes_stored: int, storage_type: str) -> None:
    """Mark task completed — bound to module-level indexing_tasks."""
    _pt_mark_completed(task_id, analysis_results, hardcodes_stored, storage_type, indexing_tasks)


def _mark_task_failed_bound(task_id: str, error: Exception) -> None:
    """Mark task failed — bound to module-level indexing_tasks."""
    _pt_mark_failed(task_id, error, indexing_tasks)


def _create_initial_task_state_bound() -> Dict:
    """Create initial task state with module-level config constants."""
    return _create_initial_task_state(CHROMADB_BATCH_SIZE, PARALLEL_BATCH_COUNT, INCREMENTAL_INDEXING_ENABLED)


async def _file_needs_reindex_bound(file_path, relative_path: str, redis_client) -> Tuple[bool, str]:
    """Check if file needs reindex — bound to module-level config and thread pool."""
    return await _file_needs_reindex(
        file_path,
        relative_path,
        redis_client,
        INCREMENTAL_INDEXING_ENABLED,
        _run_in_indexing_thread,
    )


async def recover_index_queue() -> int:
    """Restore in-memory queue from Redis on startup (#1717).

    Returns the number of recovered entries.
    """
    from .progress_tracker import recover_index_queue_into as _pt_recover

    return await _pt_recover(_tasks_lock, _index_queue)


# =============================================================================
# Bound wrappers for file_analyzer — inject thread pool and hash helpers
# =============================================================================


async def _analyze_single_file_bound(
    file_path,
    root_path_obj,
    redis_client=None,
) -> FileAnalysisResult:
    """Analyse single file — bound to module-level thread pool and config."""
    return await _fa_analyze_single_file(
        file_path,
        root_path_obj,
        _file_needs_reindex_bound,
        _run_in_indexing_thread,
        _store_file_hash,
        redis_client,
    )


async def _process_files_parallel_bound(
    all_files: List,
    root_path_obj,
    redis_client=None,
    progress_callback=None,
    total_files: int = 0,
) -> List[FileAnalysisResult]:
    """Process files in parallel — bound to module-level dependencies."""
    return await _fa_process_files_parallel(
        all_files,
        root_path_obj,
        _file_needs_reindex_bound,
        _run_in_indexing_thread,
        _store_file_hash,
        redis_client,
        progress_callback,
        total_files,
    )


# Re-bind the public API names to bound versions with original signatures.
# Tests and external callers import these from scanner and expect the
# original 3-argument signatures (no injected dependencies).
_process_files_parallel = _process_files_parallel_bound
_analyze_single_file = _analyze_single_file_bound


# =============================================================================
# Core scanning
# =============================================================================


def _finish_scan(analysis_results, files_processed: int, files_skipped: int):
    """Log incremental stats and compute statistics (#22133)."""
    _log_incremental_stats(files_processed, files_skipped, INCREMENTAL_INDEXING_ENABLED)
    if not PARALLEL_MODE_ENABLED:
        _calculate_analysis_statistics(analysis_results)
    return analysis_results


def _report_bug_prediction_run(stats: dict, run) -> None:
    """Put this scan's bug-prediction failures in its stats, with a warning, so a broken run cannot read as clean."""
    stats["bug_prediction_failed_files"] = run.failed_files
    stats["bug_prediction_contract_errors"] = run.contract_errors
    warnings = stats.setdefault("warnings", [])
    if run.contract_errors:
        warnings.append(f"Bug prediction is broken: {run.contract_errors} file(s) skipped on a contract error")
    if run.failed_files:
        warnings.append(f"Bug prediction failed on {run.failed_files} file(s)")


async def _scan_files(
    root_path_obj: Path,
    analysis_results,
    progress_callback,
    immediate_store_collection,
    redis_client,
    source_id: str | None,
    bug_prediction_run,
):
    """Gather, process and summarise the files of one scan run (#22133)."""
    total_files, all_files = await _gather_scannable_files(root_path_obj, progress_callback, _run_in_indexing_thread)

    files_processed, files_skipped = await _iterate_and_process_files(
        all_files,
        root_path_obj,
        analysis_results,
        immediate_store_collection,
        progress_callback,
        total_files,
        _file_needs_reindex_bound,
        _run_in_indexing_thread,
        _process_files_parallel_bound,
        PARALLEL_FILE_PROCESSING,
        redis_client,
        source_id=source_id,
    )

    result = _finish_scan(analysis_results, files_processed, files_skipped)
    _report_bug_prediction_run(result["stats"], bug_prediction_run)
    return result


async def _scan_and_process(
    root_path_obj: Path,
    analysis_results,
    progress_callback,
    immediate_store_collection,
    redis_client,
    source_id: str | None,
):
    """Run one scan inside its bug-prediction scan run, which ends with the scan however it ends (#22142)."""
    bug_prediction_run = _begin_bug_prediction_scan(root_path_obj)
    try:
        return await _scan_files(
            root_path_obj,
            analysis_results,
            progress_callback,
            immediate_store_collection,
            redis_client,
            source_id,
            bug_prediction_run,
        )
    finally:
        _end_bug_prediction_scan(bug_prediction_run)


async def scan_codebase(
    root_path: str | None = None,
    progress_callback: Callable | None = None,
    immediate_store_collection=None,
    redis_client=None,
    source_id: str | None = None,
) -> Metadata:
    """Scan the entire codebase using MCP-like file operations.

    Issue #315, #281, #398: Uses extracted helpers for modular processing.
    Issue #539: Added redis_client param for incremental indexing support.
    Issue #620: Refactored to use helper functions.
    """
    root_path = root_path if root_path is not None else str(PATH.PROJECT_ROOT)
    if redis_client is None and INCREMENTAL_INDEXING_ENABLED:
        redis_client = await get_redis_connection()

    try:
        results = _create_empty_analysis_results()
        return await _scan_and_process(
            Path(root_path), results, progress_callback, immediate_store_collection, redis_client, source_id
        )
    except IndexLeaseLost:
        raise
    except Exception as e:
        logger.error("Error scanning codebase: %s", e)
        raise HTTPException(status_code=500, detail="Codebase scan failed")


# =============================================================================
# Progress updater factory (bound to module state)
# =============================================================================


def _create_progress_updater(task_id: str, update_phase, update_batch_info):
    """Create a progress update callback for the given task.

    Issue #398: Extracted from do_indexing_with_progress to reduce method length.
    """
    return _ip_create_progress_updater(
        task_id,
        update_phase,
        update_batch_info,
        indexing_tasks,
        _save_task_to_redis_bound,
    )


# =============================================================================
# Subprocess entry point (bound to module state)
# =============================================================================


async def _run_indexing_subprocess(task_id: str, root_path: str, source_id: str | None = None) -> None:
    """Launch isolated indexing subprocess to prevent ChromaDB SIGSEGV (#1180).

    Delegates to subprocess_runner._run_indexing_subprocess with module-level
    state injected.  Issue #1341, #1710.
    """
    await _sr_run_indexing_subprocess(
        task_id,
        root_path,
        indexing_tasks,
        _tasks_lock,
        _create_initial_task_state_bound,
        _save_task_to_redis_bound,
        _mark_task_failed_bound,
        source_id=source_id,
    )


# =============================================================================
# Main background task
# =============================================================================


async def _run_cross_file_rules(task_id: str, root_path: str, source_id: str | None, update_progress) -> None:
    """#6747: run the cross-file rules (LSP + consolidation) and persist findings to ChromaDB.

    The findings surface in /codebase/problems alongside the per-file results. Imported lazily
    so a missing dep doesn't break the per-file pipeline. A lost claim (#22435) is not a skip.
    """
    try:
        from api.codebase_analytics.cross_file_analysis import analyze_cross_file_with_outcome

        await ensure_lease()
        outcome = await analyze_cross_file_with_outcome(
            root_path, source_id=source_id, progress_callback=update_progress
        )
        if not outcome.ran:
            # #18067: a pass that never ran is not "no findings".
            logger.warning("[Task %s] Cross-file rules did not run: %s", task_id, outcome.reason)
    except IndexLeaseLost:
        raise
    except Exception as exc:
        logger.warning("[Task %s] Cross-file analysis skipped: %s", task_id, exc)


async def _end_superseded(task_id: str, key: str) -> None:
    """End a run that lost its source claim (#22435): stop, say so once, never report a failure.

    Only this run's own task state is written; the source's run record and stored data now
    belong to the run that holds the claim, and the supervisor's terminal report is a
    no-op against a live newer run.
    """
    logger.warning("[Task %s] Index claim on %s is held by another run: stopping as superseded", task_id, key)
    async with _tasks_lock:
        indexing_tasks.setdefault(task_id, {}).update(status=STATUS_CANCELLED, error="superseded by a newer run")
    await _save_task_to_redis_bound(task_id)


async def _end_failed(task_id: str, source_id: str | None, error: Exception) -> None:
    """End a run that failed: log it, mark and save the task, record the run as failed. Call inside the handler."""
    logger.error("[Task %s] Indexing failed: %s", task_id, error, exc_info=True)
    _mark_task_failed_bound(task_id, error)
    await _save_task_to_redis_bound(task_id)
    # Served to readers, so it names the failure class only, or how many rows were lost; the text is logged above.
    reason = str(error) if isinstance(error, RowsNotStored) else f"indexing failed ({type(error).__name__})"
    await record_run_finished(source_id, task_id, STATUS_FAILED, reason)


async def _register_task(task_id: str, source_id: str | None) -> None:
    """Create and persist the task's initial state; #3685: source_id lets the stats endpoint filter by project."""
    async with _tasks_lock:
        state = _create_initial_task_state_bound()
        state["source_id"] = source_id
        if started_at := (await load_task_from_redis(task_id) or {}).get("started_at"):
            state["started_at"] = started_at  # #18764: the supervisor's first save is the run's start
        indexing_tasks[task_id] = state
        await _save_task_to_redis_bound(task_id)


async def _finish_run(
    task_id: str,
    root_path: str,
    source_id: str | None,
    analysis_results,
    hardcodes_stored,
    update_phase,
    update_progress,
) -> None:
    """Finalize a run whose phases all completed: verify, cross-file rules, mark completed, record the run."""
    update_phase("finalize", "running")
    await _save_task_to_redis_bound(task_id)  # saved before the finalize work starts

    await ensure_lease()
    await _verify_chromadb_storage(task_id, analysis_results, source_id)
    await _run_cross_file_rules(task_id, root_path, source_id, update_progress)
    await ensure_lease()
    require_every_row_stored()  # #24432: a run that lost rows ends failed, and nothing switches to it
    await switch_to_run_generation(source_id)  # #24434: only a completed run becomes what is read
    # #21003: only this advances the "latest complete run" pointer. #24541: before the run says it
    # succeeded; a record that cannot be written fails the run, and the older indexes are kept.
    await record_run_finished(source_id, task_id, STATUS_COMPLETED, strict=True)
    _mark_task_completed_bound(task_id, analysis_results, hardcodes_stored, "chromadb")
    update_phase("finalize", "completed")
    await _save_task_to_redis_bound(task_id)
    logger.info("[Task %s] Indexing completed successfully", task_id)
    await retire_superseded(source_id)  # only once the run is recorded completed; it never raises


async def do_indexing_with_progress(task_id: str, root_path: str, source_id: str | None = None):
    """Background task: Index codebase with real-time progress updates.

    Issue #281, #398: Refactored with extracted helpers for reduced complexity.
    Issue #1710: source_id scopes all storage to one project.
    """
    try:
        logger.info("[Task %s] Starting background codebase indexing for: %s", task_id, root_path)
        await _register_task(task_id, source_id)
        update_phase = partial(_update_task_phase_bound, task_id)
        update_batch_info = partial(_update_task_batch_info_bound, task_id)
        update_stats = partial(_update_task_stats_bound, task_id)
        update_progress = _create_progress_updater(task_id, update_phase, update_batch_info)
        bind_run(source_id, root_path, task_id)
        start_write_tally()

        phases = (update_progress, update_phase, update_batch_info, update_stats)
        analysis_results, hardcodes_stored = await _ip_run_indexing_phases(
            task_id, root_path, *phases, scan_codebase, _tasks_lock, indexing_tasks, source_id=source_id
        )
        done = (analysis_results, hardcodes_stored)
        await _finish_run(task_id, root_path, source_id, *done, update_phase, update_progress)

    except IndexLeaseUnverifiable as unverified:  # Redis could not answer: an infrastructure failure, not a takeover
        await _end_failed(task_id, source_id, unverified)
    except IndexLeaseLost as lost:
        await _end_superseded(task_id, str(lost))
    except Exception as e:
        await _end_failed(task_id, source_id, e)
    finally:
        await purge_if_source_deleted(source_id)  # #24541
