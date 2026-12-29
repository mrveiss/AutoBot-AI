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
    INDEX_CLAIM_TTL_S,
    INDEX_CONTENDED_RETRY_S,
    KEEPALIVE_INTERVAL_S,
)
from ..index_dedup import LOCAL_ONLY as _LOCAL_ONLY
from ..index_dedup import (
    claim_admission,
    claim_run,
    entry_key,
    find_queued,
    release_queued,
    release_run,
    running_task_for,
    source_key,
    start_keepalive,
)
from ..index_queue_reservation import ack_queue_entry_redis, outstanding_reservations, requeue_lapsed
from ..index_target import (
    _already_running_body,
    _idle_job_body,
    _queued_body,
    _SyncNeeded,
    _validate_and_get_path,
    ended_job,
    overdue_fields,
    remote_running_body,
    running_body,
    with_ended,
)
from ..progress_tracker import _forget_save_failure, _load_queue_from_redis, _remove_queue_key_redis, adopt_saved_task
from ..scanner import (
    _active_tasks,
    _index_queue,
    _persist_queue_entry,
    _pop_queue_entry_redis,
    _run_indexing_subprocess,
    _save_task_to_redis_bound,
    _tasks_lock,
    _tasks_sync_lock,
    indexing_tasks,
    load_task_from_redis,
)
from .shared import RetryChain

logger = get_logger(__name__)

router = APIRouter()

# The one live copy of the running job's id (#23018): read it through current_indexing_task_id().
_current_indexing_task_id: str | None = None


def current_indexing_task_id() -> str | None:
    """The task id of the job running in this process, or None."""
    return _current_indexing_task_id


_drain_chain = RetryChain("codebase-index-drain-retry")  # the one retry chain: it ends only when nothing waits

_NO_JOB_FOR_SOURCE = "No indexing job is currently running for this source"


def _job_is_running() -> bool:
    """Whether this process has an indexing task in flight."""
    task_id = current_indexing_task_id()
    if task_id is None:
        return False
    task = _active_tasks.get(task_id)
    return task is not None and not task.done()


async def _settle_contended(key: str) -> dict:
    """Another worker holds this source's admission (or won its claim) and has not named its task: re-read once."""
    await asyncio.sleep(INDEX_CONTENDED_RETRY_S)
    if holder := await running_task_for(key):
        return _already_running_body(holder)
    if (position := await find_queued(key, _index_queue)) is not None:  # only a found entry is "queued" (#22435)
        return _queued_body(position)
    return {
        "task_id": None,
        "status": CONTENDED,
        "message": "The source is busy (being admitted, or a previous run's writes are still landing); retry shortly.",
    }


async def _store_entry(entry: dict) -> bool:
    """Queue an entry in this process and in Redis (#1717); True = durable, False = marked local only (#23264)."""
    entry.pop(_LOCAL_ONLY, None)
    _index_queue.append(entry)
    if not (durable := await _persist_queue_entry(entry)):
        entry[_LOCAL_ONLY] = True
    return durable


async def _enqueue(source_id: str | None, root_path: str, requested_by: str) -> dict:
    """Queue this source behind the running job."""
    entry = {
        "source_id": source_id,
        "root_path": root_path,
        "queued_at": datetime.now(tz=timezone.utc).isoformat(),
        "requested_by": requested_by,
    }
    await _store_entry(entry)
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


async def _start_now(key: str, source_id: str | None, root_path: str) -> dict | None:
    """Claim the source and start its job. None = the claim was contended."""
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


async def _queued_position(key: str, source_id: str | None, root_path: str) -> int | None:
    """This source's queue position, under its key or under the key of a dev-root entry queued before #23166."""
    position = await find_queued(key, _index_queue)
    if position is None and source_id == analysis_scope(root_path):  # that entry has no source id: ``path:<root>``
        position = await find_queued(source_key(None, root_path), _index_queue)
    return position


async def _decide(key: str, source_id: str | None, root_path: str, requested_by: str) -> dict | None:
    """Follow the running job, report the queued entry, queue behind a busy worker, or start. None = contended."""
    if holder := await running_task_for(key):
        return _already_running_body(holder)
    if (position := await _queued_position(key, source_id, root_path)) is not None:  # maybe another worker's entry
        body = _queued_body(position)
    elif _job_is_running() or _index_queue:  # FIFO: a newcomer joins behind entries a finished job has not started
        body = await _enqueue(source_id, root_path, requested_by)
    else:
        return await _start_now(key, source_id, root_path)
    if not _job_is_running():  # an idle worker promotes the entry, its own or one only Redis holds (#22435)
        fire_and_forget(_start_next_queued_job(), name="codebase-index-promote-queued")
    return body


async def _admit(key: str, source_id: str | None, root_path: str, requested_by: str) -> dict | None:
    """Admit one request under the lock and the source's admission mark. None = contended (the mark is held).

    The mark makes starting and queueing one decision per source across workers: a request that finds it
    held neither starts nor queues, so the source is never both started here and queued elsewhere.
    """
    if (mark := await claim_admission(key)) is None:
        return None
    try:
        return await _decide(key, source_id, root_path, requested_by)
    finally:
        await release_queued(key, mark)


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


async def _purge_queued_duplicates(*keys: str) -> None:
    """Drop the entries still queued for a source that is starting now: here, and in Redis only that source's."""
    kept = [entry for entry in _index_queue if entry_key(entry) not in keys]
    _index_queue.clear()
    _index_queue.extend(kept)
    for key in set(keys):
        await _remove_queue_key_redis(key)


async def _start_queued_entry(job: dict) -> bool:
    """Start one dequeued entry. False = not started: its source already runs, or the launch failed (re-queued)."""
    path = job.get("root_path") or str(PATH.PROJECT_ROOT)
    source_id = job.get("source_id") or analysis_scope(path)  # a legacy root-path entry has no scope; a POST derives it
    key = source_key(source_id, path)
    task_id = str(uuid.uuid4())
    if holder := await claim_run(key, task_id):
        if holder == CONTENDED:  # the winner has not named its task: not a live holder, keep the entry for a retry
            logger.info("Queued job for %s kept: its claim is contended", path)
            if await _store_entry(job):  # acknowledged only once durably re-queued, else the reservation lapses
                await ack_queue_entry_redis(job)
        else:
            logger.info("Dropped queued job for %s: already running as %s", path, holder)
            await ack_queue_entry_redis(job)  # a deliberate drop
        return False
    await _purge_queued_duplicates(key, entry_key(job))
    try:
        await _launch_job(task_id, key, path, source_id)
    except Exception as exc:
        logger.warning("Launching the queued index job for %s failed, entry re-queued: %s", key, exc)
        if await _store_entry(job):  # as above: a local-only copy leaves the reservation to lapse and recover
            await ack_queue_entry_redis(job)
        return False
    await ack_queue_entry_redis(job)  # launched: the reservation has done its work (#23264)
    logger.info("Auto-started queued job %s for %s", task_id, path)
    return True


async def _claimed(job: dict) -> bool:
    """Whether this worker may start the entry: it reserved it, or Redis never held it (#22435, #23264).

    Two workers can hold the same Redis entry, so only the one whose reservation moved it starts it; the other's
    copy is stale (the entry started and finished elsewhere) and is dropped, not launched.
    """
    if job.get(_LOCAL_ONLY):
        return True
    return await _pop_queue_entry_redis(job) is not False  # None: Redis cannot be asked, the entry is local


async def _drain_local() -> bool:
    """Try this process's queued entries in order until one starts."""
    for _ in range(len(_index_queue)):
        if not _index_queue or _job_is_running():
            break
        if await _claimed(job := _index_queue.popleft()) and await _start_queued_entry(job):
            return True
    return False


async def _drain_shared() -> bool:
    """Try the entries only Redis holds (queued by another worker, or before a restart) until one starts."""
    for job in await _load_queue_from_redis():
        if _job_is_running():
            break
        if job not in _index_queue and await _claimed(job) and await _start_queued_entry(job):
            return True
    return False


async def _drain_once() -> bool:
    """Try the queued entries, this process's first, then the shared queue's. True = one started or a job runs."""
    return await _drain_local() or await _drain_shared() or _job_is_running()


async def _drain_pass() -> bool:
    """One drain under the lock. True = entries wait (here, in Redis, or reserved: #23264) and nothing runs."""
    async with _tasks_lock:
        await requeue_lapsed()  # what a drain that died after reserving left (#23264)
        running = await _drain_once()
        return not running and bool(_index_queue or await _load_queue_from_redis() or await outstanding_reservations())


async def _start_next_queued_job() -> None:
    """Dequeue and start the next queued job (#1133, #1717); entries left waiting start ONE never-ending RetryChain.

    A source that already runs is dropped with its later entries (#22435); a failed or contended one is re-queued.
    """
    if await _drain_pass():
        arm_drain_retry()


def arm_drain_retry() -> None:
    """Start the one drain retry chain (a no-op while one is live); its delay doubles up to the claim TTL."""
    _drain_chain.start(_drain_pass, KEEPALIVE_INTERVAL_S, INDEX_CLAIM_TTL_S)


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


async def _authorize_body_source(http_request: Request, source_id: str) -> None:
    """Issue #12358: the body's source_id is invisible to the router-level path/query dependency; authorize it."""
    from auth_middleware import get_current_user  # noqa: PLC0415

    from .shared import authorize_source_access  # noqa: PLC0415

    await authorize_source_access(source_id, await get_current_user(http_request))


def _start_source_sync(source) -> JSONResponse:
    """Start the missing clone's sync; indexing begins automatically after it."""
    from .sources import _do_sync  # noqa: PLC0415

    fire_and_forget(_do_sync(source), name="codebase-index-source-sync")
    logger.info("Source %s needs sync before indexing", source.id)
    message = "Source repository not yet cloned. Sync started — indexing will begin automatically after sync."
    return JSONResponse({"task_id": None, "status": "syncing", "message": message})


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
    if request.source_id:
        await _authorize_body_source(http_request, request.source_id)

    path_or_sync = await _validate_and_get_path(request)
    if isinstance(path_or_sync, _SyncNeeded):  # Auto-sync: source clone directory missing → trigger sync
        return _start_source_sync(path_or_sync.source)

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
    """Status of a background indexing task, JSON-shaped like the task state.

    status is "running" | "completed" | "failed" | "abandoned" | "not_found"; progress is {current, total, percent,
    current_file, operation} while running, result when completed, error when failed.
    """
    # #1179/#1210: the subprocess writes progress to Redis (fresh); the parent's in-memory copy is stale.
    task_data = await load_task_from_redis(task_id)
    if task_data is None:
        task_data = indexing_tasks.get(task_id)

    if task_data is None:
        msg = "Task not found. It may have expired or never existed."
        return JSONResponse(status_code=404, content={"task_id": task_id, "status": "not_found", "error": msg})

    response = {"task_id": task_id, "status": task_data["status"]}
    fields = ("progress", "result", "error", "started_at", "completed_at", "failed_at")
    response.update({field: task_data.get(field) for field in fields})
    return JSONResponse({**response, **await overdue_fields(task_id, task_data)})


async def _queued_job_body(source_id: str) -> dict | None:
    """This source's own request waiting behind the running job, here or in the shared queue, or None (#20513).

    ``POST /index`` queues ``{source_id, root_path, ...}`` while a job runs (``status:
    "queued"``, the word its response already uses). A queued request has no task id yet:
    one is minted when it starts, so ``task_id`` is null until the poll sees it running. Another
    worker may hold the entry, so the answer reads the shared queue too (#22435).
    """
    position = await find_queued(source_key(source_id, None), _index_queue)
    if position is None:
        return None
    return {
        "has_active_job": True,
        "task_id": None,
        "source_id": source_id,
        "status": "queued",
        "position": position,
        "message": f"Queued behind the running job (position {position})",
    }


async def _elsewhere_body(source_id: str) -> dict | None:
    """This source's job running on another worker, else its own request queued behind the running job (#22435)."""
    return await remote_running_body(source_id) or await _queued_job_body(source_id)


async def _finished_job_body(task_id: str, source_id: str) -> dict:
    """The last job's final state (#1210), or idle when that job belongs to another source (#20513)."""
    task_data = await load_task_from_redis(task_id)
    if not task_data:
        task_data = dict(indexing_tasks.get(task_id, {}))
    if task_data.get("source_id") != source_id:
        return await _elsewhere_body(source_id) or _idle_job_body(_NO_JOB_FOR_SOURCE)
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
    task_data = await load_task_from_redis(task_id) or in_memory
    if task_data.get("source_id") != source_id:
        return await _elsewhere_body(source_id) or _idle_job_body(_NO_JOB_FOR_SOURCE)
    return running_body(task_id, task_data)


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
    return JSONResponse(await current_job_body(source_id))


async def current_job_body(source_id: str) -> dict:
    """This source's job as ``/index/current`` and ``/stats`` report it; ``last_job`` once it has ended (#18764)."""
    body = await _current_job_state(source_id)
    if body.get("status") != "queued" and (ended := await ended_job(source_id, body.get("task_id"))):
        return with_ended(body, ended)
    return body


async def _current_job_state(source_id: str) -> dict:
    """The job in this process's slot, else the source's job on another worker or its queued request, else idle."""
    async with _tasks_lock:
        task_id = _current_indexing_task_id
        if task_id is None:
            return await _elsewhere_body(source_id) or _idle_job_body()
        existing_task = _active_tasks.get(task_id)
        if existing_task is None or existing_task.done():
            return await _finished_job_body(task_id, source_id)
        in_memory = dict(indexing_tasks.get(task_id, {}))
    return await _running_job_body(task_id, in_memory, source_id)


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
        _forget_save_failure(task_id)  # a cancelled task is terminal: drop its save-outage state (#18764)

        return JSONResponse({"success": True, "task_id": task_id, "message": "Indexing job cancelled successfully"})
    except Exception as e:
        logger.error("Failed to cancel task %s: %s", task_id, e)
        return JSONResponse({"success": False, "task_id": task_id, "message": "Failed to cancel job"})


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
            return JSONResponse({"success": False, "task_id": None, "message": "No indexing job is currently running"})

        task_id = _current_indexing_task_id
        existing_task = _active_tasks.get(task_id)

        if existing_task is None or existing_task.done():
            msg = "Indexing job has already completed or was not found"
            return JSONResponse({"success": False, "task_id": task_id, "message": msg})

        await adopt_saved_task(task_id, indexing_tasks)  # #18764: cancel the worker's record, not the initial one
        response = _cancel_active_task(task_id, existing_task)
        await _save_task_to_redis_bound(task_id)
        return response
