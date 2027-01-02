# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Helper for converting Celery AsyncResult to the legacy BackgroundTaskManager
response shape expected by the frontend (GH#6505).

Celery states:   PENDING → "pending"
                 STARTED → "running" (with meta progress/step if bound task)
                 PROGRESS (custom) → "running" with progress/step from meta
                 SUCCESS → "completed" with result, unless the returned payload's own
                           ``status`` is ``"error"`` (a refusal), which maps to "failed" (#17982)
                 FAILURE → "failed" with error string
"""

import asyncio
from datetime import timedelta
from typing import Any, Dict

from celery import current_app
from celery.result import AsyncResult
from fastapi import HTTPException

from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value
from utils.catalog_http_exceptions import get_catalog_http_exception

logger = get_logger(__name__)

# ---------------------------------------------------------------------------
# Helpers for latest-task-id tracking (replaces BackgroundTaskManager
# ``latest_result`` cache; stores only the Celery task ID in Redis)
# ---------------------------------------------------------------------------

_LATEST_TASK_KEY_TTL = 86400  # 24 h


def _latest_task_key_ttl() -> int:
    """The default life of a latest task id."""
    return capped_to_result_life(_LATEST_TASK_KEY_TTL)


def capped_to_result_life(wanted: int) -> int:
    """Never longer than Celery keeps the result: an expired result reads as PENDING, like a queued task (#23729).

    Celery's Redis backend keeps results for ever when ``result_expires`` is 0. The id then still goes after the
    wanted time, and the next read starts a new task. The wanted time also stands in for a value that is negative
    or no number.
    """
    expires = current_app.conf.result_expires
    try:
        seconds = int(expires.total_seconds() if isinstance(expires, timedelta) else expires)
    except (TypeError, ValueError, OverflowError):
        return wanted
    return min(wanted, seconds) if seconds > 0 else wanted


def task_result(task_id: str) -> AsyncResult:
    """The ``AsyncResult`` of *task_id*, bound to AutoBot's Celery app.

    Celery's current app is per thread: a pool thread otherwise gets an unconfigured one, whose result
    backend is disabled.
    """
    from celery_app import celery_app

    return AsyncResult(task_id, app=celery_app)


class LatestTaskUnreadable(RuntimeError):
    """The latest task of a prefix could not be read: not the same as there being none (#23729)."""


async def _analytics_redis() -> Any:
    """The Redis that holds the latest task ids; raises when there is no connection."""
    from autobot_shared.redis_client import get_async_redis_client

    redis = await get_async_redis_client(database="analytics")
    if not redis:
        raise ConnectionError("no connection to the analytics Redis")
    return redis


async def store_latest_task_id(prefix: str, task_id: str, ttl_s: int | None = None) -> bool:
    """Persist *task_id* under ``{prefix}latest_task_id``; False when it could not be: reads do not find the task."""
    try:
        redis = await _analytics_redis()
        await redis.set(
            f"{prefix}latest_task_id", task_id, ex=capped_to_result_life(ttl_s) if ttl_s else _latest_task_key_ttl()
        )
        return True
    except Exception as exc:
        logger.warning("Could not store the id of task %s, so reads do not find it: %s", task_id, type(exc).__name__)
        return False


async def get_latest_task_status(prefix: str) -> Dict[str, Any] | None:
    """Status of the task stored for *prefix*, or None when none is stored; raises :class:`LatestTaskUnreadable`."""
    try:
        raw = await (await _analytics_redis()).get(f"{prefix}latest_task_id")
        if not raw:
            return None
        result = task_result(decode_redis_value(raw))
        return await asyncio.to_thread(celery_result_to_status, result)  # asks the result backend
    except Exception as exc:
        logger.warning("Could not read the latest task of %s: %s", prefix, type(exc).__name__)
        raise LatestTaskUnreadable("the latest task could not be read") from exc


async def latest_task_status_or_503(prefix: str) -> Dict[str, Any] | None:
    """:func:`get_latest_task_status` for a route that starts a task when there is none: unreadable is HTTP 503."""
    try:
        return await get_latest_task_status(prefix)
    except LatestTaskUnreadable:
        raise get_catalog_http_exception("API_0005", "The state of the analysis cannot be read at the moment") from None


async def get_latest_task_result(prefix: str) -> Dict[str, Any] | None:
    """Return the latest completed task result for *prefix*, or *None*.

    Reads the stored Celery task_id and fetches its AsyncResult.
    Returns *None* when no completed result is available, or it cannot be read.
    """
    try:
        return await read_latest_task_result(prefix)
    except LatestTaskUnreadable:  # logged there
        return None


async def read_latest_task_result(prefix: str) -> Dict[str, Any] | None:
    """:func:`get_latest_task_result` for a caller that must tell "none" from "could not read": it raises."""
    return latest_result(await get_latest_task_status(prefix))


def latest_result(status: Dict[str, Any] | None) -> Dict[str, Any] | None:
    """What :func:`get_latest_task_result` answers for a *status* already read."""
    if status and status["status"] == "completed" and status["result"]:
        return {"result": status["result"], "completed_at": status.get("completed_at")}
    if status and status["status"] == "failed":
        # #17982: a failed scan is not "no data". Callers that read only
        # ``result`` see no result, as before; those that read ``error`` can
        # now tell the two apart.
        return {"error": status["error"], "completed_at": status.get("completed_at")}
    return None


def answer_for_unfinished_task(status: Dict[str, Any] | None) -> Dict[str, Any] | None:
    """What a read answers instead of queueing again, or None when it may queue (#23729).

    A pending or running task is answered with its own id; a failed one is reported, and
    only an explicit start asks for another. The task's error text is not passed on.
    """
    if not status or status["status"] == "completed":
        return None
    if status["status"] == "failed":
        message = "The last analysis failed; start a new one to try again."
        return {"status": "failed", "task_id": status["task_id"], "message": message}
    message = "Analysis is queued or running; poll this endpoint, or start a new one with the POST analyze route."
    return {"status": "pending", "task_id": status["task_id"], "message": message}


def _refusal_message(returned: Any) -> str | None:
    """The message of a task that RETURNED an error payload instead of raising, else None.

    Celery records a returned value as SUCCESS whatever it says, so a task that
    refuses (an unresolvable source, nothing to scan) used to surface as
    ``completed`` / ``progress 100`` / ``error None``: "scanned nothing" and
    "scanned and found nothing" were the same observable (#17982). The payload's
    own ``status`` is the discriminator every analytics task already writes.
    """
    if isinstance(returned, dict) and returned.get("status") == "error":
        return str(returned.get("message") or "the task reported an error without a message")
    return None


def _refused_status(task_id: str, payload: Dict[str, Any], message: str) -> Dict[str, Any]:
    """The status dict for a task that finished by refusing: failed, with its reason."""
    return {
        "task_id": task_id,
        "status": "failed",
        "progress": 0.0,
        "current_step": None,
        "started_at": payload.get("started_at"),
        "completed_at": payload.get("completed_at"),
        "error": message,
        "result": payload.get("result"),
    }


def celery_result_to_status(result: AsyncResult) -> Dict[str, Any] | None:
    """Return a status dict compatible with the old BackgroundTaskManager API.

    Returns *None* only when the task ID is completely unknown to Celery
    (PENDING with no metadata — Celery returns PENDING for unknown IDs too).
    Callers should treat a bare PENDING as 404-or-pending depending on context.
    """
    state = result.state
    info = result.info or {}

    if state == "PENDING":
        return {
            "task_id": result.id,
            "status": "pending",
            "progress": 0.0,
            "current_step": None,
            "started_at": None,
            "completed_at": None,
            "error": None,
            "result": None,
        }

    if state in ("STARTED", "PROGRESS"):
        meta = info if isinstance(info, dict) else {}
        return {
            "task_id": result.id,
            "status": "running",
            "progress": meta.get("progress", 0.0),
            "current_step": meta.get("step"),
            "started_at": meta.get("started_at"),
            "completed_at": None,
            "error": None,
            "result": None,
        }

    if state == "SUCCESS":
        payload = info if isinstance(info, dict) else {}
        refusal = _refusal_message(payload.get("result", info))
        if refusal is not None:
            return _refused_status(result.id, payload, refusal)
        return {
            "task_id": result.id,
            "status": "completed",
            "progress": 100.0,
            "current_step": "Complete",
            "started_at": payload.get("started_at"),
            "completed_at": payload.get("completed_at"),
            "error": None,
            "result": payload.get("result", info),
        }

    # FAILURE, REVOKED, or any other terminal state
    error_str = str(info) if not isinstance(info, dict) else info.get("error", str(info))
    return {
        "task_id": result.id,
        "status": "failed",
        "progress": 0.0,
        "current_step": None,
        "started_at": None,
        "completed_at": None,
        "error": error_str,
        "result": None,
    }


def known_task_status_or_404(task_id: str) -> Dict[str, Any]:
    """Status of a Celery task, or HTTP 404 when the ID is unknown or still bare-PENDING.

    Celery reports PENDING for IDs it has never seen, so for the polling
    endpoints that cannot tell "queued" from "never existed" a bare PENDING is
    treated as not found. One home for the five endpoints that carried this
    3-line check verbatim (#18557); endpoints that must return PENDING keep
    calling :func:`celery_result_to_status` directly.
    """
    status = celery_result_to_status(task_result(task_id))
    if status is None or status["status"] == "pending":
        raise HTTPException(status_code=404, detail=f"Task {task_id} not found")
    return status
