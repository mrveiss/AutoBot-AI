# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Batch Job Processing Manager API

Issue #584: User-facing batch job processing system for managing long-running
batch operations like data processing, file conversion, report generation, etc.

Issue #1287: Consolidated from batch.py — legacy batch optimization endpoints
(status, load, chat-init) merged here from the former api/batch module.
"""

import asyncio
import json
import uuid
from datetime import datetime, timezone
from typing import Dict, List

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from api.batch_dispatch import dispatch_batch
from api.schemas_workflows import (
    APIBatchRequest,
    BatchChatInitResponse,
    BatchJob,
    BatchJobCreate,
    BatchJobDeleteResponse,
    BatchJobList,
    BatchJobStatus,
    BatchJobType,
    BatchLoadResponse,
    BatchLogEntry,
    BatchSchedule,
    BatchScheduleDeleteResponse,
    BatchScheduleUpdate,
    BatchStatusResponse,
    BatchTemplate,
    BatchTemplateDeleteResponse,
)
from api.system_health import ComponentHealth, KnownProbes, register_health_probe
from auth_middleware import get_current_user
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from autobot_shared.models.pagination import PaginationParams
from autobot_shared.redis_client import get_async_redis_client, get_redis_client
from autobot_shared.redis_utils import decode_redis_value
from security.session_company import resolve_company_scope
from services import batch_job_ownership as ownership
from services.batch_job_store import UnreadableRecord, cancel_job
from services.batch_job_store import deserialize_job as _deserialize_job
from services.batch_job_store import get_job_key as _get_job_key
from services.batch_job_store import get_job_record
from services.batch_job_store import get_logs_key as _get_logs_key
from services.batch_job_store import get_schedule_key as _get_schedule_key
from services.batch_job_store import serialize_job as _serialize_job

logger = get_logger(__name__)
router = APIRouter(tags=["batch-jobs", "management"])


# =============================================================================
# Data Models
# =============================================================================


# =============================================================================
# Helper Functions
# =============================================================================
#
# Issue #12439: _get_job_key / _get_logs_key / _serialize_job / _deserialize_job
# are re-exported from services.batch_job_store (the canonical implementation
# shared with tasks/batch_job_tasks.py) so this module keeps its existing
# private-name call sites and test seams unchanged.


def _redis_or_503():
    """The main-database Redis client, or 503 when it is unavailable."""
    redis_client = get_redis_client(database="main")
    if not redis_client:
        raise HTTPException(status_code=503, detail="Redis service unavailable")
    return redis_client


def _owned(redis_client, found, namespace, label: str, entity_id: str, current_user: dict) -> None:
    """404 unless *found*, then the ownership check; every job/template/schedule route's guard (#744)."""
    if not found:
        raise HTTPException(status_code=404, detail=f"{label} {entity_id} not found")
    ownership.require_access(redis_client, namespace, entity_id, current_user, label)


def _read_job(redis_client, job_key: str) -> BatchJob | None:
    """The job, or None when absent or (logged) unreadable, bad utf-8 included (#18751)."""
    try:
        job_data = get_job_record(redis_client, job_key)
        return _deserialize_job(job_data) if job_data else None
    except UnreadableRecord:
        logger.error("batch job record %s is unreadable", job_key, exc_info=True)
        return None


def _load_owned_job(redis_client, job_id: str, current_user: dict):
    """The ``(key, BatchJob)`` of a job the caller may access (404 when absent or unreadable, ownership-checked)."""
    job_key = _get_job_key(job_id)
    job = _read_job(redis_client, job_key)
    _owned(redis_client, job, ownership.JOBS, "Job", job_id, current_user)  # unreadable: 404, as for a missing record
    return job_key, job


def _get_template_key(template_id: str) -> str:
    """Generate Redis key for template data"""
    return f"batch:template:{template_id}"


def _require_croniter():
    """Lazy-import croniter; raise 503 if the optional dep isn't installed.

    Issue #12439: croniter is a hard requirement in requirements.txt, but
    startup-import-smoke runs with it (and 28 other optional deps)
    deliberately NOT installed to verify the app still imports. A
    module-level ``from croniter import croniter`` here would hard-fail
    that check since ``api/`` is imported at startup; deferring the import
    to call-time (where croniter IS installed in every real deployment)
    fixes that without weakening the dependency. Mirrors the local-import
    pattern in llc/scheduler/routine_scheduler.py.
    """
    try:
        from croniter import CroniterError, croniter
    except ImportError:
        raise HTTPException(status_code=503, detail="Batch scheduling unavailable — croniter not installed")
    return croniter, CroniterError


# =============================================================================
# Job Management Endpoints
# =============================================================================


@router.post("", response_model=BatchJob)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="create_batch_job",
    error_code_prefix="BATCH_JOBS",
)
async def create_batch_job(
    job_data: BatchJobCreate,
    current_user: dict = Depends(get_current_user),
):
    """
    Create a new batch job.

    Issue #744: Requires authenticated user.

    Args:
        job_data: Job creation request data

    Returns:
        BatchJob: Created job with ID and initial status
    """
    redis_client = _redis_or_503()

    job_id = str(uuid.uuid4())
    now = datetime.now(tz=timezone.utc)

    job = BatchJob(
        job_id=job_id,
        name=job_data.name,
        job_type=job_data.job_type,
        status=BatchJobStatus.pending,
        progress=0,
        parameters=job_data.parameters,
        created_at=now,
    )

    ownership.create_record(
        redis_client, ownership.JOBS, job_id, _get_job_key(job_id), _serialize_job(job), current_user, now.timestamp()
    )

    logger.info("Created batch job %s: %s", job_id, job_data.name)
    return job


@router.get("", response_model=BatchJobList)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="list_batch_jobs",
    error_code_prefix="BATCH_JOBS",
)
async def list_batch_jobs(
    status: BatchJobStatus | None = Query(None, description="Filter by status"),
    job_type: BatchJobType | None = Query(None, description="Filter by type"),
    pagination: PaginationParams = Depends(),
    current_user: dict = Depends(get_current_user),
):
    """
    List all batch jobs with optional filtering and pagination.

    Issue #744: Requires authenticated user.

    Args:
        status: Filter by job status
        job_type: Filter by job type
        pagination: Limit and offset for result pagination

    Returns:
        BatchJobList: List of jobs with counts
    """
    redis_client = _redis_or_503()

    job_ids = ownership.visible_ids(redis_client, ownership.JOBS, redis_client.smembers("batch:jobs:all"), current_user)
    jobs = []
    status_counts: Dict[str, int] = {}

    for job_id in job_ids:
        job_key = _get_job_key(job_id)
        job = _read_job(redis_client, job_key)
        if job is None:  # absent or unreadable
            continue
        status_counts[job.status.value] = status_counts.get(job.status.value, 0) + 1

        if status and job.status != status:
            continue
        if job_type and job.job_type != job_type:
            continue

        jobs.append(job)

    jobs.sort(key=lambda j: j.created_at, reverse=True)
    total_count = len(jobs)
    jobs = jobs[pagination.offset : pagination.offset + pagination.limit]

    return BatchJobList(jobs=jobs, total_count=total_count, status_counts=status_counts)


@router.get("/status", response_model=BatchStatusResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_batch_status",
    error_code_prefix="BATCH_JOBS",
)
async def get_batch_status(current_user: dict = Depends(get_current_user)):
    """Get batch processing service status (authenticated: its shadowing removal must not open it, #18720)."""
    return {
        "status": "healthy",
        "service": "batch_processor",
        "capabilities": ["batch_load", "chat_init"],
        "max_batch_size": 10,
        "timeout": 30,
        "timestamp": datetime.now(tz=timezone.utc).isoformat(),
    }


@router.get("/chat-init", response_model=BatchChatInitResponse)
@router.post("/chat-init", response_model=BatchChatInitResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="batch_chat_initialization",
    error_code_prefix="BATCH_JOBS",
)
async def batch_chat_initialization(request: Request, current_user: dict = Depends(get_current_user)):
    """
    Optimized endpoint for chat interface initialization.
    Returns all data needed to start the chat in one request.
    Supports both GET and POST methods.

    ``request`` lets the helpers below reach live app state (#13558); it adds
    no field to the request or response schema.
    """
    import time

    start_time = time.time()
    logger.info("Starting batch chat initialization...")

    company = await resolve_company_scope(request, current_user)  # a refusal (403) is the caller's answer, not a 500
    try:
        results = await asyncio.gather(
            get_chat_sessions(request.app, current_user.get("username"), company),
            get_system_health(),
            get_service_health_legacy(),
            get_settings(request.app),
            return_exceptions=True,
        )

        chat_sessions = results[0] if not isinstance(results[0], Exception) else {"sessions": []}
        system_health = results[1] if not isinstance(results[1], Exception) else {"status": "unknown"}
        service_health = results[2] if not isinstance(results[2], Exception) else {"status": "unknown"}
        settings = results[3] if not isinstance(results[3], Exception) else {}

        response = {
            "chat_sessions": chat_sessions,
            "system_health": system_health,
            "service_health": service_health,
            "settings": settings,
            "timing": {"total_ms": (time.time() - start_time) * 1000},
        }

        logger.info(
            "Batch chat init completed in %.2fms",
            (time.time() - start_time) * 1000,
        )
        return response

    except Exception as e:
        logger.error("Batch chat initialization failed: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.get("/{job_id}", response_model=BatchJob)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_batch_job",
    error_code_prefix="BATCH_JOBS",
)
async def get_batch_job(
    job_id: str,
    current_user: dict = Depends(get_current_user),
):
    """
    Get detailed information about a specific job.

    Issue #744: Requires authenticated user.

    Args:
        job_id: Job ID

    Returns:
        BatchJob: Full job details
    """
    redis_client = _redis_or_503()

    return _load_owned_job(redis_client, job_id, current_user)[1]


@router.delete("/{job_id}", response_model=BatchJobDeleteResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="delete_batch_job",
    error_code_prefix="BATCH_JOBS",
)
async def delete_batch_job(
    job_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Cancel and delete a batch job; an owner can delete an unreadable record too (#744, #18751)."""
    redis_client = _redis_or_503()
    job_key = _get_job_key(job_id)
    _owned(redis_client, redis_client.exists(job_key), ownership.JOBS, "Job", job_id, current_user)  # no deserialising
    job = _read_job(redis_client, job_key)  # None when unreadable: not provably running, so deleted as not running
    if job is not None and job.status == BatchJobStatus.running:
        job.status = BatchJobStatus.cancelled
        redis_client.set(job_key, _serialize_job(job))

    redis_client.delete(job_key)
    redis_client.srem("batch:jobs:all", job_id)
    ownership.forget_owner(redis_client, ownership.JOBS, job_id)
    redis_client.zrem("batch:jobs:created", job_id)

    redis_client.delete(_get_logs_key(job_id))

    logger.info("Deleted batch job %s", job_id)
    return {"status": "success", "job_id": job_id, "message": "Job deleted"}


@router.post("/{job_id}/run", response_model=BatchJob)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="run_batch_job",
    error_code_prefix="BATCH_JOBS",
)
async def run_batch_job_now(
    job_id: str,
    current_user: dict = Depends(get_current_user),
):
    """
    Trigger on-demand execution of a batch job.

    Issue #12439: shares the exact same Celery entry point
    (``tasks.run_batch_job``) as the scheduled dispatcher, so manual "run
    now" and cron-driven execution go through one execution path. 409 for a running or cancelled job (#18751).

    Args:
        job_id: Job ID

    Returns:
        BatchJob: Current job state (status unchanged until the worker
        picks up the task and transitions it to running).
    """
    redis_client = _redis_or_503()

    _, job = _load_owned_job(redis_client, job_id, current_user)
    if job.status in (BatchJobStatus.running, BatchJobStatus.cancelled):
        raise HTTPException(status_code=409, detail=f"Job {job_id} is already {job.status.value}")

    # Issue #12439: local import — tasks.batch_job_tasks pulls in the full
    # tasks/__init__.py registration chain; deferring it to call-time keeps
    # this module's own import surface light. The precedent this comment cited
    # until #13558 -- a "local-import pattern used elsewhere in this file" --
    # was three imports of a module deleted in #567: the same break repeated.
    from tasks.batch_job_tasks import run_batch_job

    run_batch_job.delay(job_id)
    logger.info("Queued on-demand run of batch job %s", job_id)
    return job


@router.post("/{job_id}/cancel", response_model=BatchJob)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="cancel_batch_job",
    error_code_prefix="BATCH_JOBS",
)
async def cancel_batch_job(job_id: str, current_user: dict = Depends(get_current_user)):
    """Mark a job cancelled and stop further processing; the job and its logs are kept (#18751)."""
    redis_client = _redis_or_503()
    job = cancel_job(redis_client, _load_owned_job(redis_client, job_id, current_user)[1])
    _owned(redis_client, job, ownership.JOBS, "Job", job_id, current_user)  # None: record deleted mid-cancel -> 404
    return job


@router.get("/{job_id}/logs", response_model=List[BatchLogEntry])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_job_logs",
    error_code_prefix="BATCH_JOBS",
)
async def get_job_logs(
    job_id: str,
    current_user: dict = Depends(get_current_user),
):
    """
    Get execution logs for a specific job.

    Issue #744: Requires authenticated user.

    Args:
        job_id: Job ID

    Returns:
        List[BatchLogEntry]: Job execution logs
    """
    redis_client = _redis_or_503()

    _owned(redis_client, redis_client.exists(_get_job_key(job_id)), ownership.JOBS, "Job", job_id, current_user)

    log_entries = redis_client.lrange(_get_logs_key(job_id), 0, -1)

    logs = []
    for entry_bytes in log_entries:
        entry = json.loads(decode_redis_value(entry_bytes))
        logs.append(BatchLogEntry(**entry))

    return logs


# =============================================================================
# Template Management Endpoints
# =============================================================================


@router.get("/templates/", response_model=List[BatchTemplate])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="list_batch_templates",
    error_code_prefix="BATCH_JOBS",
)
async def list_batch_templates(
    current_user: dict = Depends(get_current_user),
):
    """
    List all batch job templates.

    Issue #744: Requires authenticated user.
    """
    redis_client = _redis_or_503()

    template_ids = ownership.visible_ids(
        redis_client, ownership.TEMPLATES, redis_client.smembers("batch:templates:all"), current_user
    )
    templates = []

    for template_id in template_ids:
        template_key = _get_template_key(template_id)
        template_data = redis_client.get(template_key)

        if template_data:
            template_dict = json.loads(decode_redis_value(template_data))
            templates.append(BatchTemplate(**template_dict))

    return templates


@router.post("/templates/", response_model=BatchTemplate)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="create_batch_template",
    error_code_prefix="BATCH_JOBS",
)
async def create_batch_template(
    name: str,
    job_type: BatchJobType,
    parameters: Dict,
    current_user: dict = Depends(get_current_user),
):
    """
    Create a new batch job template.

    Issue #744: Requires authenticated user.
    """
    redis_client = _redis_or_503()

    template_id = str(uuid.uuid4())
    template = BatchTemplate(
        template_id=template_id,
        name=name,
        job_type=job_type,
        parameters=parameters,
        created_at=datetime.now(tz=timezone.utc),
    )

    key = _get_template_key(template_id)
    payload = template.model_dump_json()
    ownership.create_record(redis_client, ownership.TEMPLATES, template_id, key, payload, current_user)

    logger.info("Created batch template %s: %s", template_id, name)
    return template


@router.get("/templates/{template_id}", response_model=BatchTemplate)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_batch_template",
    error_code_prefix="BATCH_JOBS",
)
async def get_batch_template(
    template_id: str,
    current_user: dict = Depends(get_current_user),
):
    """
    Get a specific batch job template.

    Issue #744: Requires authenticated user.
    """
    redis_client = _redis_or_503()

    template_key = _get_template_key(template_id)
    template_data = redis_client.get(template_key)

    _owned(redis_client, template_data, ownership.TEMPLATES, "Template", template_id, current_user)

    template_dict = json.loads(decode_redis_value(template_data))
    return BatchTemplate(**template_dict)


@router.delete("/templates/{template_id}", response_model=BatchTemplateDeleteResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="delete_batch_template",
    error_code_prefix="BATCH_JOBS",
)
async def delete_batch_template(
    template_id: str,
    current_user: dict = Depends(get_current_user),
):
    """
    Delete a batch job template.

    Issue #744: Requires authenticated user.
    """
    redis_client = _redis_or_503()

    template_key = _get_template_key(template_id)
    _owned(redis_client, redis_client.exists(template_key), ownership.TEMPLATES, "Template", template_id, current_user)

    redis_client.delete(template_key)
    redis_client.srem("batch:templates:all", template_id)
    ownership.forget_owner(redis_client, ownership.TEMPLATES, template_id)

    logger.info("Deleted batch template %s", template_id)
    return {"status": "success", "template_id": template_id}


# =============================================================================
# Schedule Management Endpoints
# =============================================================================


@router.get("/schedules/", response_model=List[BatchSchedule])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="list_batch_schedules",
    error_code_prefix="BATCH_JOBS",
)
async def list_batch_schedules(
    current_user: dict = Depends(get_current_user),
):
    """
    List all batch job schedules.

    Issue #744: Requires authenticated user.
    """
    redis_client = _redis_or_503()

    schedule_ids = ownership.visible_ids(
        redis_client, ownership.SCHEDULES, redis_client.smembers("batch:schedules:all"), current_user
    )
    schedules = []

    for schedule_id in schedule_ids:
        schedule_key = _get_schedule_key(schedule_id)
        schedule_data = redis_client.get(schedule_key)

        if schedule_data:
            schedule_dict = json.loads(decode_redis_value(schedule_data))
            schedules.append(BatchSchedule(**schedule_dict))

    return schedules


@router.post("/schedules/", response_model=BatchSchedule)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="create_batch_schedule",
    error_code_prefix="BATCH_JOBS",
)
async def create_batch_schedule(
    job_id: str,
    cron_expression: str,
    enabled: bool = True,
    current_user: dict = Depends(get_current_user),
):
    """
    Create a new batch job schedule.

    Issue #744: Requires authenticated user.
    """
    redis_client = _redis_or_503()

    _owned(redis_client, redis_client.exists(_get_job_key(job_id)), ownership.JOBS, "Job", job_id, current_user)

    # Issue #12439: a brand-new schedule must fire on its next cron tick, not
    # immediately — dispatch_due_batch_schedules() treats next_run <= now as
    # due, so seeding next_run=now made every new schedule fire on the very
    # next beat tick regardless of cron_expression.
    croniter, CroniterError = _require_croniter()
    try:
        next_run = croniter(cron_expression, datetime.now(tz=timezone.utc)).get_next(datetime)
    except (CroniterError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"Invalid cron_expression: {exc}")

    schedule_id = str(uuid.uuid4())
    schedule = BatchSchedule(
        schedule_id=schedule_id,
        job_id=job_id,
        cron_expression=cron_expression,
        enabled=enabled,
        next_run=next_run,
    )

    key = _get_schedule_key(schedule_id)
    payload = schedule.model_dump_json()
    ownership.create_record(redis_client, ownership.SCHEDULES, schedule_id, key, payload, current_user)

    logger.info("Created batch schedule %s for job %s", schedule_id, job_id)
    return schedule


@router.patch("/schedules/{schedule_id}", response_model=BatchSchedule)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="update_batch_schedule",
    error_code_prefix="BATCH_JOBS",
)
async def update_batch_schedule(
    schedule_id: str,
    update: BatchScheduleUpdate,
    current_user: dict = Depends(get_current_user),
):
    """
    Partially update a batch job schedule (e.g. toggle ``enabled``).

    Issue #12380: frontend's ``toggleSchedule`` PATCHes this route with
    ``{ enabled }`` to flip a schedule on/off; only fields present on the
    request body are applied, matching PATCH semantics.

    Issue #744: Requires authenticated user.
    """
    redis_client = _redis_or_503()

    schedule_key = _get_schedule_key(schedule_id)
    schedule_data = redis_client.get(schedule_key)

    _owned(redis_client, schedule_data, ownership.SCHEDULES, "Schedule", schedule_id, current_user)

    schedule = BatchSchedule(**json.loads(decode_redis_value(schedule_data)))
    updates = update.model_dump(exclude_unset=True)

    # Issue #12439: recompute next_run when the cron expression changes or the
    # schedule is (re-)enabled, so it fires on its next cron tick rather than
    # the stale next_run left over from before the edit/while disabled.
    recompute_next_run = "cron_expression" in updates or updates.get("enabled") is True

    for field, value in updates.items():
        setattr(schedule, field, value)

    if recompute_next_run:
        croniter, CroniterError = _require_croniter()
        try:
            schedule.next_run = croniter(schedule.cron_expression, datetime.now(tz=timezone.utc)).get_next(datetime)
        except (CroniterError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=f"Invalid cron_expression: {exc}")

    redis_client.set(schedule_key, schedule.model_dump_json())

    logger.info("Updated batch schedule %s: %s", schedule_id, updates)
    return schedule


@router.delete("/schedules/{schedule_id}", response_model=BatchScheduleDeleteResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="delete_batch_schedule",
    error_code_prefix="BATCH_JOBS",
)
async def delete_batch_schedule(
    schedule_id: str,
    current_user: dict = Depends(get_current_user),
):
    """
    Delete a batch job schedule.

    Issue #744: Requires authenticated user.
    """
    redis_client = _redis_or_503()

    schedule_key = _get_schedule_key(schedule_id)
    _owned(redis_client, redis_client.exists(schedule_key), ownership.SCHEDULES, "Schedule", schedule_id, current_user)

    redis_client.delete(schedule_key)
    redis_client.srem("batch:schedules:all", schedule_id)
    ownership.forget_owner(redis_client, ownership.SCHEDULES, schedule_id)

    logger.info("Deleted batch schedule %s", schedule_id)
    return {"status": "success", "schedule_id": schedule_id}


# =============================================================================
# Health Check Endpoint
# =============================================================================


# Issue #6914 / #10476: hand-written async probe so that tests can monkeypatch
# get_async_redis_client at module scope on this module (api.batch_jobs) rather
# than on autobot_shared.redis_client, which makes per-test isolation trivial.
@register_health_probe(KnownProbes.BATCH_JOBS)
async def probe_batch_jobs(request) -> ComponentHealth:
    """Async health probe: ping Redis and return the batch-jobs data contract.

    Returns ``data`` with ``redis_connected`` (bool) and ``service`` (str) so
    the frontend can read ``probes[name=batch_jobs].data`` from /api/system/health.
    Degrades gracefully when the client is unavailable or ping fails (#10476).
    """
    try:
        client = await get_async_redis_client(database="main")
        if client is None:
            return ComponentHealth(
                name="batch_jobs",
                status="down",
                detail="redis client unavailable",
                data={"redis_connected": False, "service": "batch_jobs_manager"},
            )
        await client.ping()
        return ComponentHealth(
            name="batch_jobs",
            status="ok",
            data={"redis_connected": True, "service": "batch_jobs_manager"},
        )
    except Exception as exc:
        return ComponentHealth(
            name="batch_jobs",
            status="down",
            detail=f"probe error: {type(exc).__name__}",
            data={"redis_connected": False, "service": "batch_jobs_manager"},
        )


# =============================================================================
# Legacy Batch Optimization Endpoints (migrated from api/batch.py, Issue #1287)
# =============================================================================


@router.post("/load", response_model=BatchLoadResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="batch_load",
    error_code_prefix="BATCH_JOBS",
)
async def batch_load(batch_request: APIBatchRequest, request: Request, current_user: dict = Depends(get_current_user)):
    """Run several allow-listed GETs in one call, each dispatched through the ASGI app (#18765).

    Every sub-request carries the caller's own credentials, so the target route's dependencies
    (including admin gates) run and its own status lands in its result slot.
    """
    return BatchLoadResponse(results=await dispatch_batch(request, batch_request.requests))


async def get_chat_sessions(app, username: str | None, company):
    """The caller's own chat sessions (the ``GET /chat/sessions`` listing, #21653), narrowed to *company* (#21997)."""
    manager = getattr(app.state, "chat_history_manager", None)
    if not manager:
        return {"sessions": []}
    from api.chat_sessions import list_user_sessions

    try:
        return company.listing(await list_user_sessions(manager, username, company))
    except Exception as e:
        logger.warning("Failed to get chat sessions: %s", e)
        return {"sessions": []}


async def get_system_health():
    """Get system health status"""
    return {
        "status": "healthy",
        "backend": "connected",
        "timestamp": datetime.now(tz=timezone.utc).isoformat(),
        "mode": "batch_optimized",
    }


async def get_service_health_legacy():
    """Get service health status (legacy batch init)"""
    return {
        "status": "online",
        "healthy": 1,
        "total": 1,
        "warnings": 0,
        "errors": 0,
    }


async def get_settings(app):
    """Get user settings; `app` is passed in, not imported (#13558)."""
    try:
        if hasattr(app.state, "settings"):
            return app.state.settings

        return {
            "theme": "light",
            "language": "en",
            "notifications": True,
            "auto_scroll": True,
        }
    except Exception as e:
        logger.warning("Failed to get settings: %s", e)
        return {}
