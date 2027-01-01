# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Resolving an index request to the path to index (Issue #398 + #1133), and the admission answers
(#22435), split from endpoints/indexing.py to keep that file under its size limit."""

from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import HTTPException

from autobot_shared.security.path_validator import validate_project_path

from . import progress_tracker, run_status
from .index_dedup import peek_running_task, source_key

#: ``abandoned`` is only ever presented, never stored (run_status), and the job is over all the same.
_ENDED_STATUSES = run_status.TERMINAL_STATUSES | {run_status.STATUS_ABANDONED}
_ABANDONED_REASON = "The run stopped reporting and was abandoned"

if TYPE_CHECKING:
    from .endpoints.indexing import IndexCodebaseRequest


class _SyncNeeded:
    """Sentinel returned when a code source needs syncing before indexing."""

    def __init__(self, source):
        self.source = source


async def _resolve_source_path(source_id: str) -> "str | _SyncNeeded":
    """The clone path of a registered source, or a ``_SyncNeeded`` when its checkout is missing (#1133)."""
    from .source_paths import holds_foreign_clone
    from .source_storage import get_source

    source = await get_source(source_id)
    if source is None or holds_foreign_clone(source):
        raise HTTPException(status_code=404, detail=f"Source {source_id} not found")
    if not source.clone_path:
        from .source_models import SourceStatus
        from .source_paths import make_clone_path
        from .source_storage import save_source as _save

        source.clone_path = make_clone_path(source.id)
        source.status = SourceStatus.SYNCING
        await _save(source)
    if not Path(source.clone_path).is_dir():
        return _SyncNeeded(source)
    return source.clone_path


def _resolve_root_path(root_path: str) -> str:
    """The resolved directory of a dev-mode ``root_path`` under an allowed project root (#20513)."""
    try:
        target_path = validate_project_path(root_path, must_exist=True)
    except (ValueError, PermissionError):
        raise HTTPException(status_code=400, detail="Invalid or inaccessible path")
    try:
        is_dir = target_path.is_dir()
    except OSError:
        raise HTTPException(status_code=400, detail="Cannot access path")
    if not is_dir:
        raise HTTPException(status_code=400, detail="Path is not a directory")
    return str(target_path.resolve())


async def _validate_and_get_path(
    request: "IndexCodebaseRequest",
) -> "str | _SyncNeeded":
    """Validate request and return the resolved index path (Issue #398 + #1133).

    Returns the path string when ready. Returns a ``_SyncNeeded`` sentinel when
    the source's clone directory does not exist and a sync must run first.
    """
    if request.source_id:
        return await _resolve_source_path(request.source_id)
    if request.root_path:
        return _resolve_root_path(request.root_path)
    # Unreachable through the route: the request model refuses a body naming neither.
    raise HTTPException(status_code=400, detail="exactly one of source_id and root_path is required")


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


def _idle_job_body(message: str = "No indexing job is currently running") -> dict:
    return {"has_active_job": False, "task_id": None, "status": "idle", "message": message}


def running_body(task_id: str, task_data: dict) -> dict:
    """The answer for a source whose job is running: its id and progress, from the task record (#1210)."""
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


async def remote_running_body(source_id: str) -> dict | None:
    """This source's job running on any worker, found by its shared run claim and task record, or None (#22435).

    The shared drain can start a queued source on another worker, so a poll that reaches a worker without the
    job must not answer idle (the client would stop tracking a job that still runs). A poll only reads: it
    never releases a dead holder's claim (``peek_running_task``); a claimer does that.
    """
    task_id = await peek_running_task(source_key(source_id, None))
    if task_id is None:
        return None
    task_data = await progress_tracker.load_task_from_redis(task_id) or {}
    return running_body(task_id, {"source_id": source_id, **task_data})


async def ended_job(source_id: str, task_id: str | None = None) -> dict | None:
    """How this source's job ended, ``{task_id, status, error}``, from the task record the status route reads (#18764).

    Without *task_id* the source's run record names the newest run. That record's status answers when the task
    record has expired, or still says running for a run that is ``abandoned``. None while the job has not ended.
    """
    run: dict = {}
    if task_id is None:
        run = (await run_status.run_response_fields(source_id))["run"] or {}
        task_id = run.get("run_id")
    if not task_id:
        return None
    task = await progress_tracker.load_task_from_redis(task_id) or {}
    if task.get("source_id") not in (None, source_id):
        return None
    status = task.get("status")
    if status not in run_status.TERMINAL_STATUSES:
        run = run or (await run_status.run_response_fields(source_id))["run"] or {}
        status = run.get("status") if run.get("run_id") == task_id else None
    if status not in _ENDED_STATUSES:
        return None
    reason = _ABANDONED_REASON if status == run_status.STATUS_ABANDONED else None
    return {"task_id": task_id, "status": status, "error": task.get("error") or run.get("reason") or reason}


def with_ended(body: dict, ended: dict) -> dict:
    """*body* with ``last_job``; a body that still says running is over, so it takes how the job ended (#18764)."""
    if body.get("status") == run_status.STATUS_RUNNING:
        body = {**body, "has_active_job": False, "status": ended["status"], "error": ended["error"]}
    return {**body, "last_job": ended}


async def overdue_fields(task_id: str, task_data: dict) -> dict:
    """What replaces a task record's ``running`` when the run record says that job has ended (#18764)."""
    if task_data.get("status") != run_status.STATUS_RUNNING or not task_data.get("source_id"):
        return {}
    ended = await ended_job(task_data["source_id"], task_id)
    return {"status": ended["status"], "error": ended["error"]} if ended else {}
