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
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, model_validator

from api.source_scope import SourceIdQuery, require_source_id
from auth_middleware import get_current_user
from autobot_shared.async_compat import fire_and_forget
from autobot_shared.logging_manager import get_logger
from autobot_shared.security.path_validator import PROJECT_ALLOWED_ROOTS, validate_path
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
    claim_queued,
    claim_run,
    entry_key,
    queued_position,
    release_queued,
    release_run,
    running_task_for,
    source_key,
    start_keepalive,
)
from ..progress_tracker import _save_task_to_redis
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
    if not await claim_queued(key, _index_queue):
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
    await release_queued(key)  # the queue entry now says it is queued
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
        start_keepalive(key, task_id, task, lambda: _save_task_to_redis(task_id, indexing_tasks))
    except Exception:
        if task is not None:
            task.cancel()
        if _current_indexing_task_id == task_id:
            _current_indexing_task_id = None
        _active_tasks.pop(task_id, None)
        await release_run(key, task_id)
        raise


async def start_or_queue_index(source_id: str | None, root_path: str, requested_by: str = "api") -> dict:
    """The one admission check for an index request: start, follow the running job, or queue once.

    One job per source (#22435): a source already running anywhere starts nothing and
    queues nothing, it is answered with the running job's task id; a source already
    queued is answered with its existing position. Every caller that starts or queues
    indexing (POST /index, the post-sync trigger, the auto-index hook) comes through here.
    """
    key = source_key(source_id, root_path)
    async with _tasks_lock:
        holder = await running_task_for(key)
        if holder:
            return _already_running_body(holder)
        if _job_is_running():
            return await _enqueue_once(key, source_id, root_path, requested_by)
        task_id = str(uuid.uuid4())
        holder = await claim_run(key, task_id)
        if holder:
            return _already_running_body(holder)
        await _launch_job(task_id, key, root_path, source_id)
    logger.info("Indexing task %s started for %s", task_id, root_path)
    return {
        "task_id": task_id,
        "status": "started",
        "message": (
            f"Indexing started in background. Poll /api/analytics/codebase/index/status/{task_id} for progress."
        ),
    }


class _SyncNeeded:
    """Sentinel returned when a code source needs syncing before indexing."""

    def __init__(self, source):
        self.source = source


async def _validate_and_get_path(
    request: IndexCodebaseRequest,
) -> "str | _SyncNeeded":
    """Validate request and return the resolved index path (Issue #398 + #1133).

    Returns the path string when ready. Returns a ``_SyncNeeded`` sentinel when
    the source's clone directory does not exist and a sync must run first.
    """
    if request.source_id:
        from ..source_storage import get_source

        source = await get_source(request.source_id)
        if source is None:
            raise HTTPException(
                status_code=404,
                detail=f"Source {request.source_id} not found",
            )
        if not source.clone_path:
            from ..source_models import SourceStatus
            from ..source_paths import make_clone_path

            source.clone_path = make_clone_path(source.id)
            source.status = SourceStatus.SYNCING
            from ..source_storage import save_source as _save

            await _save(source)

        if not Path(source.clone_path).is_dir():
            return _SyncNeeded(source)

        return source.clone_path
    if request.root_path:
        try:
            safe_path_str = validate_path(request.root_path, must_exist=True, allowed_roots=PROJECT_ALLOWED_ROOTS)
            target_path = Path(safe_path_str)
        except (ValueError, PermissionError):
            raise HTTPException(
                status_code=400,
                detail="Invalid or inaccessible path",
            )
        try:
            if not target_path.is_dir():
                raise HTTPException(
                    status_code=400,
                    detail="Path is not a directory",
                )
        except OSError:
            raise HTTPException(
                status_code=400,
                detail="Cannot access path",
            )
        return str(target_path.resolve())
    # Unreachable through the route: the request model refuses a body naming neither.
    raise HTTPException(status_code=400, detail="exactly one of source_id and root_path is required")


async def _start_next_queued_job() -> None:
    """Dequeue and start the next pending indexing job (#1133, #1717).

    A queued entry whose source is already running (another worker, or a request that
    started it directly meanwhile) is dropped, not run twice (#22435).
    """
    async with _tasks_lock:
        while _index_queue and not _job_is_running():
            next_job = _index_queue.popleft()
            await _pop_queue_entry_redis()  # #1717: keep in-memory and Redis in sync
            key = entry_key(next_job)
            next_path = next_job.get("root_path") or str(PATH.PROJECT_ROOT)
            task_id = str(uuid.uuid4())
            holder = await claim_run(key, task_id)
            if holder:
                logger.info("Dropped queued job for %s: already running as %s", next_path, holder)
                continue
            await _launch_job(task_id, key, next_path, next_job.get("source_id"))
            logger.info("Auto-started queued job %s for %s", task_id, next_path)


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
    source_id = request.source_id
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
