# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Codebase indexing endpoints
"""

import asyncio
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, model_validator

from api.source_scope import SourceIdQuery, analysis_scope, require_source_id
from auth_middleware import get_current_user
from autobot_shared.async_compat import fire_and_forget
from autobot_shared.logging_manager import get_logger
from constants.path_constants import PATH
from security.human_admin import HUMAN_ADMIN_DEPENDENCIES


class IndexCodebaseRequest(BaseModel):
    """Request model for indexing a codebase path."""

    root_path: str | None = Field(
        default=None,
        description="Dev mode (#20513): a path under an allowed project root. Exclusive with source_id.",
    )
    source_id: str | None = Field(
        default=None,
        description="Code source registry ID (#1133). Resolves to the source's clone_path. Exclusive with root_path.",
    )

    @model_validator(mode="after")
    def _exactly_one_target(self) -> "IndexCodebaseRequest":
        """Exactly one of ``source_id`` and ``root_path`` (#20513).

        An empty body used to index AutoBot's own project root, so a client that
        forgot the source silently indexed the wrong tree. ``root_path`` stays as the
        explicit dev mode; naming both is ambiguous, naming neither is the old default.
        """
        if bool(self.source_id) == bool(self.root_path):
            raise ValueError("exactly one of source_id and root_path is required")
        if self.source_id:
            require_source_id(self.source_id, "indexing job")
        return self


from autobot_shared.error_boundaries import ErrorCategory, bounded, with_error_handling

from ..index_dedup import (
    CONTENDED,
    INDEX_CONTENDED_RETRY_S,
    KEEPALIVE_INTERVAL_S,
    claim_queued,
    claim_run,
    entry_key,
    find_queued,
    queued_position,
    release_queued,
    release_run,
    running_task_for,
    source_key,
    start_keepalive,
)
from ..index_target import _SyncNeeded, _validate_and_get_path
from ..progress_tracker import _remove_queue_key_redis
from ..scanner import (
    _active_tasks,
    _index_queue,
    _load_task_from_redis,
    _persist_queue_entry,
    _pop_queue_entry_redis,
    _run_indexing_subprocess,
    _tasks_lock,
    _tasks_sync_lock,
    indexing_tasks,
)

logger = get_logger(__name__)

router = APIRouter()

# The one live copy of the running job's id (#23018): read it through current_indexing_task_id().
_current_indexing_task_id: str | None = None


def current_indexing_task_id() -> str | None:
    """The task id of the job running in this process, or None."""
    return _current_indexing_task_id


_DRAIN_RETRY_MAX = 5  # passes, one claim-expiry apart, before the queue waits for the next finished job

_NO_JOB_FOR_SOURCE = "No indexing job is currently running for this source"


def _job_is_running() -> bool:
    """Whether this process has an indexing task in flight."""
    task_id = current_indexing_task_id()
    if task_id is None:
        return False
    task = _active_tasks.get(task_id)
    return task is not None and not task.done()


def _already_running_body(task_id: str) -> dict:
    """The running job's identity, so the caller follows it instead of starting another (#22435)."""
    return {
        "task_id": task_id,
        "status": "already_running",
        "message": (
            "An indexing job for this source is already running. Poll "
            f"/api/analytics/codebase/index/status/{task_id} for progress."
        ),
    }


async def _settle_contended(key: str) -> dict:
    """Another worker won the claim and has not named its task: re-read once, else tell the caller to poll."""
    await asyncio.sleep(INDEX_CONTENDED_RETRY_S)
    if holder := await running_task_for(key):
        return _already_running_body(holder)
    return {
        "task_id": None,
        "status": CONTENDED,
        "message": "Another worker is starting an indexing job for this source; it will show as running shortly.",
    }


def _queued_body(position: int) -> dict:
    return {
        "task_id": None,
        "status": "queued",
        "position": position,
        "message": (
            f"Queued behind current job (position {position}). "
            "The job will start automatically when the running job finishes."
        ),
    }


async def _enqueue_once(key: str, source_id: str | None, root_path: str, requested_by: str) -> dict:
    """Queue this source behind the running job, or report its existing position (idempotent).

    Issue #1717: persists the queue entry to Redis for restart survival.
    """
    mark = await claim_queued(key, _index_queue)
    if mark is None:
        position = await queued_position(key, _index_queue)
        logger.info("Indexing already queued (position %d): %s", position, root_path)
        return _queued_body(position)
    entry = {
        "source_id": source_id,
        "root_path": root_path,
        "queued_at": datetime.now(tz=timezone.utc).isoformat(),
        "requested_by": requested_by,
    }
    _index_queue.append(entry)
    await _persist_queue_entry(entry)
    await release_queued(key, mark)  # the queue entry now says it is queued
    logger.info("Indexing queued (position %d): %s", len(_index_queue), root_path)
    return _queued_body(len(_index_queue))


async def _launch_job(task_id: str, key: str, root_path: str, source_id: str | None) -> None:
    """Start the indexing task for a claimed source and wire its cleanup. Caller holds the lock.

    A launch that raises gives the claim and the running-job id back before re-raising.
    """
    global _current_indexing_task_id
    task = None
    try:
        _current_indexing_task_id = task_id
        task = asyncio.get_running_loop().create_task(_run_indexing_subprocess(task_id, root_path, source_id=source_id))
        _active_tasks[task_id] = task
        task.add_done_callback(_create_cleanup_callback(task_id, key))
        start_keepalive(key, task_id, task)
    except Exception:
        if task is not None:
            task.cancel()
        if _current_indexing_task_id == task_id:
            _current_indexing_task_id = None
        _active_tasks.pop(task_id, None)
        await release_run(key, task_id)
        raise


async def _admit(key: str, source_id: str | None, root_path: str, requested_by: str) -> dict | None:
    """Admit one request under the lock: follow, queue or start. None = the claim was contended."""
    if holder := await running_task_for(key):
        return _already_running_body(holder)
    if _job_is_running() or _index_queue:  # FIFO: a newcomer joins behind entries a finished job has not yet started
        body = await _enqueue_once(key, source_id, root_path, requested_by)
        if not _job_is_running():
            fire_and_forget(_start_next_queued_job(), name="codebase-index-promote-queued")
        return body
    if (position := await find_queued(key, _index_queue)) is not None:
        # Queued already, possibly by another worker: the queue consumer promotes it and drops the entry as it starts.
        fire_and_forget(_start_next_queued_job(), name="codebase-index-promote-queued")
        return _queued_body(position)
    task_id = str(uuid.uuid4())
    if holder := await claim_run(key, task_id):
        return None if holder == CONTENDED else _already_running_body(holder)
    await _launch_job(task_id, key, root_path, source_id)
    logger.info("Indexing task %s started for %s", task_id, root_path)
    return {
        "task_id": task_id,
        "status": "started",
        "message": (
            f"Indexing started in background. Poll /api/analytics/codebase/index/status/{task_id} for progress."
        ),
    }


async def start_or_queue_index(source_id: str | None, root_path: str, requested_by: str = "api") -> dict:
    """The one admission check for an index request: start, follow the running job, or queue once.

    One job per source (#22435): a source already running anywhere starts nothing and
    queues nothing, it is answered with the running job's task id; a source already
    queued is answered with its existing position. Every caller that starts or queues
    indexing (POST /index, the post-sync trigger, the auto-index hook) comes through here.
    """
    key = source_key(source_id, root_path)
    async with _tasks_lock:
        body = await _admit(key, source_id, root_path, requested_by)
    return body if body is not None else await _settle_contended(key)


async def _purge_queued_duplicates(key: str) -> None:
    """Drop the entries still queued for a source that is starting now: here, and in Redis only that source's."""
    kept = [entry for entry in _index_queue if entry_key(entry) != key]
    _index_queue.clear()
    _index_queue.extend(kept)
    await _remove_queue_key_redis(key)


async def _requeue(job: dict) -> None:
    """Put a dequeued entry back, in this process and in Redis, behind the others."""
    _index_queue.append(job)
    await _persist_queue_entry(job)


async def _start_queued_entry(job: dict) -> bool:
    """Start one dequeued entry. False = not started: its source already runs, or the launch failed (re-queued)."""
    path = job.get("root_path") or str(PATH.PROJECT_ROOT)
    key = source_key(job.get("source_id"), path)
    task_id = str(uuid.uuid4())
    if holder := await claim_run(key, task_id):
        if holder == CONTENDED:  # the winner has not named its task: not a live holder, keep the entry for a retry
            logger.info("Queued job for %s kept: its claim is contended", path)
            await _requeue(job)
        else:
            logger.info("Dropped queued job for %s: already running as %s", path, holder)
        return False
    await _purge_queued_duplicates(key)
    try:
        await _launch_job(task_id, key, path, job.get("source_id"))
    except Exception as exc:
        logger.warning("Launching the queued index job for %s failed, entry re-queued: %s", key, exc)
        await _requeue(job)
        return False
    logger.info("Auto-started queued job %s for %s", task_id, path)
    return True


async def _drain_once() -> bool:
    """Try the queued entries in order until one starts. True = one started or a job runs."""
    for _ in range(len(_index_queue)):
        if not _index_queue or _job_is_running():
            break
        job = _index_queue.popleft()
        await _pop_queue_entry_redis(job)  # #1717: this entry, by value; never another worker's head
        if await _start_queued_entry(job):
            return True
    return _job_is_running()


async def _start_next_queued_job(attempt: int = 0) -> None:
    """Dequeue and start the next pending indexing job (#1133, #1717).

    An entry whose source already runs is dropped, and so is any later entry of the source
    that starts, so a duplicate never causes a second run (#22435). An entry that fails to
    launch or whose claim is contended goes to the back of the queue and the next one is
    tried; a pass that leaves entries queued with nothing running is retried after a delay,
    a bounded number of times, so an accepted job is not left waiting for a finish that
    never comes.
    """
    async with _tasks_lock:
        running = await _drain_once()
        stalled = bool(_index_queue) and not running
    if stalled and attempt < _DRAIN_RETRY_MAX:
        fire_and_forget(_retry_drain(attempt + 1), name="codebase-index-drain-retry")
    elif stalled:
        logger.warning("Queued index jobs still waiting after %d retries; the next finished job starts them", attempt)


async def _retry_drain(attempt: int) -> None:
    await asyncio.sleep(KEEPALIVE_INTERVAL_S)
    await _start_next_queued_job(attempt)


async def _finish_job(task_id: str, key: str) -> None:
    """Release the source claim, then start the next queued job."""
    await release_run(key, task_id)
    await _start_next_queued_job()


def _create_cleanup_callback(task_id: str, key: str):
    """Create cleanup callback for task completion (Issue #398 + #1133: auto-dequeue)."""

    def cleanup_task(t):
        global _current_indexing_task_id
        with _tasks_sync_lock:
            _active_tasks.pop(task_id, None)
            if _current_indexing_task_id == task_id:
                _current_indexing_task_id = None
        fire_and_forget(_finish_job(task_id, key), name="codebase-index-finish-job")
        logger.info("🧹 Task %s cleaned up", task_id)

    return cleanup_task


@router.post("/index")
@bounded(60.0)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="index_codebase",
    error_code_prefix="CODEBASE",
)
async def index_codebase(http_request: Request, request: IndexCodebaseRequest):
    """
    Start background indexing of a codebase path (Issue #398: refactored, #1133: queued).

    Requires exactly one of source_id (code source registry) or root_path (#20513).
    Returns immediately with a task_id. If another job is running, queues the request.
    """
    # Issue #12358: the source_id here arrives in the request body, so the
    # router-level require_source_access dependency (path/query only) cannot see
    # it. Authorize it explicitly before resolving the source's clone path.
    if request.source_id:
        from auth_middleware import get_current_user  # noqa: PLC0415

        from .shared import authorize_source_access  # noqa: PLC0415

        user = await get_current_user(http_request)
        await authorize_source_access(request.source_id, user)

    path_or_sync = await _validate_and_get_path(request)

    # Auto-sync: source clone directory missing → trigger sync
    if isinstance(path_or_sync, _SyncNeeded):
        source = path_or_sync.source
        from .sources import _do_sync

        fire_and_forget(_do_sync(source), name="codebase-index-source-sync")
        logger.info("Source %s needs sync before indexing", source.id)
        return JSONResponse(
            {
                "task_id": None,
                "status": "syncing",
                "message": (
                    "Source repository not yet cloned. "
                    "Sync started — indexing will begin "
                    "automatically after sync."
                ),
            }
        )

    root_path = path_or_sync
    # #23166: a dev-mode root_path run gets its own analysis scope, never no source (that dropped every source's rows)
    source_id = request.source_id or analysis_scope(root_path)
    logger.info("Indexing path: %s", root_path)

    return JSONResponse(await start_or_queue_index(source_id, root_path))


@router.get("/index/status/{task_id}", dependencies=[Depends(get_current_user)])
@bounded(60.0)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_indexing_status",
    error_code_prefix="CODEBASE",
)
async def get_indexing_status(task_id: str):
    """
    Get the status of a background indexing task

    Returns:
    - task_id: The unique task identifier
    - status: "running" | "completed" | "failed" | "not_found"
    - progress: {current, total, percent, current_file, operation} (if running)
    - result: Final indexing results (if completed)
    - error: Error message (if failed)
    """
    # #1179/#1210: Subprocess writes progress to Redis, not parent memory.
    # Prefer Redis (fresh) over in-memory (stale initial state).
    task_data = await _load_task_from_redis(task_id)
    if task_data is None:
        task_data = indexing_tasks.get(task_id)

    if task_data is None:
        return JSONResponse(
            status_code=404,
            content={
                "task_id": task_id,
                "status": "not_found",
                "error": "Task not found. It may have expired or never existed.",
            },
        )

    response = {
        "task_id": task_id,
        "status": task_data["status"],
        "progress": task_data.get("progress"),
        "result": task_data.get("result"),
        "error": task_data.get("error"),
        "started_at": task_data.get("started_at"),
        "completed_at": task_data.get("completed_at"),
        "failed_at": task_data.get("failed_at"),
    }

    return JSONResponse(response)


def _idle_job_body(message: str = "No indexing job is currently running") -> dict:
    return {"has_active_job": False, "task_id": None, "status": "idle", "message": message}


def _queued_job_body(source_id: str) -> dict | None:
    """This source's own request waiting behind the running job, or None (#20513).

    ``POST /index`` queues ``{source_id, root_path, ...}`` while a job runs (``status:
    "queued"``, the word its response already uses). A queued request has no task id yet:
    one is minted when it starts, so ``task_id`` is null until the poll sees it running.
    """
    for position, entry in enumerate(list(_index_queue), start=1):
        if entry.get("source_id") == source_id:
            return {
                "has_active_job": True,
                "task_id": None,
                "source_id": source_id,
                "status": "queued",
                "position": position,
                "message": f"Queued behind the running job (position {position})",
            }
    return None


async def _finished_job_body(task_id: str, source_id: str) -> dict:
    """The last job's final state (#1210), or idle when that job belongs to another source (#20513)."""
    task_data = await _load_task_from_redis(task_id)
    if not task_data:
        task_data = dict(indexing_tasks.get(task_id, {}))
    if task_data.get("source_id") != source_id:
        return _queued_job_body(source_id) or _idle_job_body(_NO_JOB_FOR_SOURCE)
    return {
        "has_active_job": False,
        "task_id": task_id,
        "source_id": task_data.get("source_id"),
        "status": task_data.get("status", "unknown"),
        "result": task_data.get("result"),
        "error": task_data.get("error"),
        "message": "Last indexing job has completed",
    }


async def _running_job_body(task_id: str, in_memory: dict, source_id: str) -> dict:
    """The running job's state, or idle when that job belongs to another source (#20513).

    The subprocess updates Redis, not the parent's in-memory dict, so fresh state
    comes from Redis for progress to advance (#1210).
    """
    task_data = await _load_task_from_redis(task_id) or in_memory
    if task_data.get("source_id") != source_id:
        return _queued_job_body(source_id) or _idle_job_body(_NO_JOB_FOR_SOURCE)
    return {
        "has_active_job": True,
        "task_id": task_id,
        "source_id": task_data.get("source_id"),
        "status": task_data.get("status", "running"),
        "progress": task_data.get("progress"),
        "phases": task_data.get("phases"),
        "batches": task_data.get("batches"),
        "stats": task_data.get("stats"),
        "started_at": task_data.get("started_at"),
        "message": "Indexing job is in progress",
    }


@router.get("/index/current")
@bounded(60.0)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_current_indexing_job",
    error_code_prefix="CODEBASE",
)
async def get_current_indexing_job(source_id: SourceIdQuery):
    """
    Get the status of the currently running indexing job, if it belongs to ``source_id``.

    One job runs at a time across all sources (#20491). A job that belongs to another
    source is not reported: the answer for this source is its own request queued behind
    that job (``status: "queued"``, ``task_id: null``), else idle (#20513).

    Returns:
    - has_active_job: Whether an indexing job of this source is running or queued
    - task_id: The current job's task ID (if running or just finished)
    - source_id: The source it indexes (always the requested one when a job is named)
    - status: Current job status
    - progress: Current progress details
    """
    # All accesses to shared state under lock
    async with _tasks_lock:
        task_id = _current_indexing_task_id
        if task_id is None:
            return JSONResponse(_queued_job_body(source_id) or _idle_job_body())
        existing_task = _active_tasks.get(task_id)
        if existing_task is None or existing_task.done():
            return JSONResponse(await _finished_job_body(task_id, source_id))
        in_memory = dict(indexing_tasks.get(task_id, {}))
    return JSONResponse(await _running_job_body(task_id, in_memory, source_id))


def _cancel_active_task(task_id: str, existing_task) -> JSONResponse:
    """Helper for cancel_indexing_job. Ref: #1088."""
    global _current_indexing_task_id
    try:
        existing_task.cancel()
        logger.info("\U0001f6d1 Cancelled indexing task: %s", task_id)

        if task_id in indexing_tasks:
            indexing_tasks[task_id]["status"] = "cancelled"
            indexing_tasks[task_id]["error"] = "Cancelled by user"
            indexing_tasks[task_id]["failed_at"] = datetime.now(tz=timezone.utc).isoformat()

        _current_indexing_task_id = None
        _active_tasks.pop(task_id, None)

        return JSONResponse(
            {
                "success": True,
                "task_id": task_id,
                "message": "Indexing job cancelled successfully",
            }
        )
    except Exception as e:
        logger.error("Failed to cancel task %s: %s", task_id, e)
        return JSONResponse(
            {
                "success": False,
                "task_id": task_id,
                "message": "Failed to cancel job",
            }
        )


@router.post("/index/cancel", dependencies=HUMAN_ADMIN_DEPENDENCIES)
@bounded(60.0)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="cancel_indexing_job",
    error_code_prefix="CODEBASE",
)
async def cancel_indexing_job():
    """
    Cancel the currently running indexing job

    Returns:
    - success: Whether the cancellation was successful
    - task_id: The cancelled job's task ID
    - message: Status message
    """
    # All accesses to shared state under lock
    async with _tasks_lock:
        if _current_indexing_task_id is None:
            return JSONResponse(
                {
                    "success": False,
                    "task_id": None,
                    "message": "No indexing job is currently running",
                }
            )

        task_id = _current_indexing_task_id
        existing_task = _active_tasks.get(task_id)

        if existing_task is None or existing_task.done():
            return JSONResponse(
                {
                    "success": False,
                    "task_id": task_id,
                    "message": "Indexing job has already completed or was not found",
                }
            )

        return _cancel_active_task(task_id, existing_task)
