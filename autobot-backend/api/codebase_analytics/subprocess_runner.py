# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Isolated indexing subprocess launcher and watchdog.

Issue #2364: Extracted from scanner.py to isolate subprocess lifecycle from
the main scanning orchestration.

Public functions
----------------
- _handle_subprocess_crash  — mark task failed in Redis after crash
- _wait_with_watchdog       — wait for subprocess with progress watchdog
- _run_indexing_subprocess  — launch subprocess + supervise until exit
"""

import asyncio
import sys
from functools import partial
from pathlib import Path

from autobot_shared.logging_manager import get_logger
from autobot_shared.subprocess_reap import kill_and_reap

from .collection_retirement import purge_if_source_deleted
from .indexing_executor import (
    _SUBPROCESS_HARD_TIMEOUT,
    _SUBPROCESS_PROGRESS_TIMEOUT,
    _SUBPROCESS_WATCHDOG_INTERVAL,
)
from .progress_tracker import _forget_save_failure, adopt_saved_task, load_task_from_redis
from .run_status import (
    STATUS_CANCELLED,
    STATUS_FAILED,
    STATUS_KILLED,
    TERMINAL_STATUSES,
    RunKilled,
    hard_timeout_kill_reason,
    record_run_finished,
    record_run_started,
    status_for_returncode,
    watchdog_kill_reason,
)

logger = get_logger(__name__)


#: Reasons recorded for a terminal status recovered from the task state.  They are served to
#: readers, so they name the outcome only; the task's error text stays in the task state and the log.
_RECOVERED_REASONS = {
    STATUS_FAILED: "indexing failed",
    STATUS_KILLED: "indexing worker was killed",
    STATUS_CANCELLED: "cancelled by user",
}


async def _record_terminal_if_done(task_id: str, source_id: str | None) -> bool:
    """Backstop (#21003): a task left in a terminal state is recorded with that status.

    The worker records its own outcome, but the Redis state can say ``completed``
    or ``failed`` while that record write never landed (or the hard timeout fired
    in between); the record would stay ``running`` and later read ``abandoned``.
    ``record_run_finished`` keeps the first terminal status of a run, so this is
    idempotent when the record is already right.  True when the task was terminal.
    """
    status = (await load_task_from_redis(task_id) or {}).get("status")
    if status not in TERMINAL_STATUSES:
        return False
    await record_run_finished(source_id, task_id, status, _RECOVERED_REASONS.get(status, ""))
    return True


async def _mark_crashed(task_id, returncode, mark_task_failed_fn, save_task_fn, source_id, kill_reason) -> None:
    """Mark the task failed/killed in Redis and record the run's terminal status (#21003)."""
    status = status_for_returncode(returncode)
    reason = kill_reason or f"Indexing subprocess crashed (exit code {returncode})"
    error_type = RunKilled if status == STATUS_KILLED else RuntimeError
    mark_task_failed_fn(task_id, error_type(reason))
    await save_task_fn(task_id)
    # The findings it stored stay, labelled partial.
    await record_run_finished(source_id, task_id, status, reason)


async def _handle_subprocess_crash(
    task_id: str,
    returncode: int,
    mark_task_failed_fn,
    save_task_fn,
    source_id: str | None = None,
    kill_reason: str = "",
) -> None:
    """Mark indexing task failed/killed in Redis after subprocess crash (#1180).

    Only updates state if the subprocess did not already write a terminal
    status (completed/failed/cancelled) before crashing.  A task already
    terminal is recorded with that status instead (#21003 backstop).

    Parameters
    ----------
    mark_task_failed_fn:
        Callable ``(task_id, error)`` bound to module-level indexing_tasks.
    save_task_fn:
        Async callable ``(task_id)`` that persists task state to Redis.
    kill_reason:
        Why the supervisor killed the worker (progress timeout or hard
        timeout), when it did; otherwise the exit code is the reason.
    """
    logger.error("[Task %s] Indexing subprocess crashed (exit code %d)", task_id, returncode)
    if not await _record_terminal_if_done(task_id, source_id):
        await _mark_crashed(task_id, returncode, mark_task_failed_fn, save_task_fn, source_id, kill_reason)


def _progress_snapshot(task_data: dict) -> tuple:
    """What counts as liveness in a task state: counters, operation and phase.

    #18055: a phase transition is liveness too.  Hashing only the progress
    counters made every legitimately-silent step fatal -- the bulk problem
    upsert ran past the window and the worker was killed before anything was
    persisted.
    `or {}`, not a default: a legacy or partial state dict can carry the key
    with an explicit null, and `.get(k, {})` returns that null.  An
    AttributeError here escapes the watchdog and leaves the child running
    unwatched -- the supervisor catches only TimeoutError.
    """
    progress = task_data.get("progress") or {}
    phases = task_data.get("phases") or {}
    return (
        progress.get("current"),
        progress.get("total"),
        progress.get("operation"),
        phases.get("current_phase"),
        len(phases.get("phases_completed") or []),
    )


def _track_progress(task_data: dict, last_snapshot, last_time: float) -> tuple:
    """Update the watchdog's view of a task: (snapshot, time it last changed, idle seconds once past the timeout)."""
    # #18055: a record that cannot be read is no sign of life, so the idle clock keeps running.
    snapshot = _progress_snapshot(task_data) if task_data else last_snapshot
    now = asyncio.get_running_loop().time()
    if snapshot != last_snapshot:
        return snapshot, now, None
    return last_snapshot, last_time, (int(now - last_time) if now - last_time > _SUBPROCESS_PROGRESS_TIMEOUT else None)


async def _kill_stale(proc, task_id: str, idle: int, kill_reasons: list[str] | None) -> None:
    """Kill a worker that made no progress for *idle* seconds, recording why (#1341, #21003)."""
    logger.error("[Task %s] Subprocess stale for %d seconds, killing (no progress update)", task_id, idle)
    if kill_reasons is not None:
        kill_reasons.append(watchdog_kill_reason(idle, _SUBPROCESS_PROGRESS_TIMEOUT))
    await kill_and_reap(proc, bounded=True)


async def _readable_record(task_id: str) -> dict:
    """The task record, or ``{}`` when it cannot be used: unreadable, absent or damaged (#18055)."""
    record = await load_task_from_redis(task_id)
    try:
        if not isinstance(record.get("status"), (str, type(None))):
            return {}
        _progress_snapshot(record)
    except (AttributeError, TypeError):
        return {}
    return record


async def _wait_after_terminal(proc, task_id: str) -> int:
    """The worker saved its outcome: allow the progress window for its exit, then end it; the saved outcome stands."""
    try:
        return await asyncio.wait_for(proc.wait(), timeout=_SUBPROCESS_PROGRESS_TIMEOUT)
    except asyncio.TimeoutError:
        logger.error("[Task %s] Worker saved its outcome but did not exit, killing it", task_id)
        await kill_and_reap(proc, bounded=True)
        return -9


async def _wait_with_watchdog(
    proc: asyncio.subprocess.Process, task_id: str, kill_reasons: list[str] | None = None
) -> int:
    """Wait for subprocess with progress watchdog (#1341).

    Periodically reads the task state from Redis. If no progress update is observed for
    ``_SUBPROCESS_PROGRESS_TIMEOUT`` seconds, the subprocess is killed.
    #21003: the cause is appended to ``kill_reasons`` first (both kill paths return -9).
    """
    last_progress_snapshot = None
    last_progress_time = asyncio.get_running_loop().time()

    while True:
        try:
            return await asyncio.wait_for(proc.wait(), timeout=_SUBPROCESS_WATCHDOG_INTERVAL)
        except asyncio.TimeoutError:
            pass  # Process still running — check progress

        task_data = await _readable_record(task_id)
        if task_data.get("status") in TERMINAL_STATUSES:
            return await _wait_after_terminal(proc, task_id)
        last_progress_snapshot, last_progress_time, idle = _track_progress(
            task_data, last_progress_snapshot, last_progress_time
        )
        if idle is not None:
            await _kill_stale(proc, task_id, idle, kill_reasons)
            return -9


async def _kill_worker(proc) -> None:
    """Kill the worker and reap it; a worker that already exited is not an error."""
    await kill_and_reap(proc, bounded=True)


async def _wait_for_exit(proc, task_id: str, source_id: str | None, kill_reasons: list[str]) -> int:
    """Wait for the worker under the hard timeout; return its exit code (-9 when killed here).

    #21003: a cancelled supervisor must not leave the worker running -- the orphan
    would keep writing findings -- so it kills it, records the run ``cancelled``
    (a terminal status: a late ``completed`` from the orphan is ignored) and re-raises.
    """
    try:
        return await asyncio.wait_for(
            _wait_with_watchdog(proc, task_id, kill_reasons), timeout=_SUBPROCESS_HARD_TIMEOUT
        )
    except asyncio.TimeoutError:
        logger.error("[Task %s] Subprocess exceeded hard timeout of %d seconds", task_id, _SUBPROCESS_HARD_TIMEOUT)
        kill_reasons.append(hard_timeout_kill_reason(_SUBPROCESS_HARD_TIMEOUT))
        await _kill_worker(proc)
        return -9
    except asyncio.CancelledError:
        logger.warning("[Task %s] Indexing cancelled; killing the worker", task_id)
        await _kill_worker(proc)
        await record_run_finished(source_id, task_id, STATUS_CANCELLED, _RECOVERED_REASONS[STATUS_CANCELLED])
        raise


async def _spawn_worker(cmd: list[str], task_id: str, source_id: str | None):
    """Start the worker.  A start that fails after the run was recorded as started is recorded ``failed``."""
    try:
        return await asyncio.create_subprocess_exec(*cmd)
    except Exception as exc:
        await record_run_finished(
            source_id, task_id, STATUS_FAILED, f"worker could not be started ({type(exc).__name__})"
        )
        raise


async def _launch_and_wait(task_id: str, root_path: str, source_id: str | None) -> tuple[int, str]:
    """Launch the worker and wait for it; returns its exit code and why the supervisor killed it ('' if it did not)."""
    cmd = [sys.executable, str(Path(__file__).parent / "indexing_worker.py"), task_id, root_path]
    if source_id:
        cmd.append(source_id)

    await record_run_started(source_id, task_id)
    logger.info("[Task %s] Launching isolated indexing subprocess (#1180)", task_id)
    proc = await _spawn_worker(cmd, task_id, source_id)

    kill_reasons: list[str] = []
    returncode = await _wait_for_exit(proc, task_id, source_id, kill_reasons)
    return returncode, kill_reasons[0] if kill_reasons else ""


async def _run_indexing_subprocess(
    task_id: str,
    root_path: str,
    indexing_tasks: dict,
    tasks_lock: asyncio.Lock,
    create_initial_state_fn,
    save_task_fn,
    mark_task_failed_fn,
    source_id: str | None = None,
) -> None:
    """Run indexing in an isolated subprocess so its ChromaDB client cannot SIGSEGV the KB's (#1180).

    A crash is marked failed in Redis (#1341: hard timeout and progress watchdog; #1710: source_id scopes it).
    create_initial_state_fn() returns the initial task state, save_task_fn(task_id) persists it to Redis (async),
    mark_task_failed_fn(task_id, error) marks it failed.
    """
    try:
        async with tasks_lock:
            # #20491: known from the first save, so no reader takes it for another source's job.
            indexing_tasks[task_id] = {**create_initial_state_fn(), "source_id": source_id}
            await save_task_fn(task_id)
        adopt_fn = partial(adopt_saved_task, indexing_tasks=indexing_tasks)
        await _supervise_subprocess(task_id, root_path, mark_task_failed_fn, save_task_fn, source_id, adopt_fn)
    finally:
        # #18764: the worker's saves clear the worker's set; this process's record ends with its supervision.
        _forget_save_failure(task_id)


async def _supervise_subprocess(
    task_id: str, root_path: str, mark_task_failed_fn, save_task_fn, source_id, adopt_fn=None
) -> None:
    """Wait for the indexing subprocess; record a crash as failed, a clean exit as terminal.

    #24541: however the run ends (cancelled too), what it wrote for a deleted source is removed.
    """
    try:
        returncode, kill_reason = await _launch_and_wait(task_id, root_path, source_id)
        if returncode != 0:
            if adopt_fn:
                await adopt_fn(task_id)  # #18764: keep the worker's progress and started_at on the failed record
            await _handle_subprocess_crash(
                task_id, returncode, mark_task_failed_fn, save_task_fn, source_id=source_id, kill_reason=kill_reason
            )
        else:
            logger.info("[Task %s] Subprocess completed successfully (rc=0)", task_id)
            await _record_terminal_if_done(task_id, source_id)
    finally:
        await purge_if_source_deleted(source_id)  # a killed worker could not do this itself
