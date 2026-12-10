# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Batch job scheduling + execution plumbing (#12439).

Background
----------
``api/batch_jobs.py`` has always stored ``BatchJob`` and ``BatchSchedule``
records in Redis, but nothing ever consumed them: schedules (cron_expression
+ enabled) sat as inert metadata, and jobs themselves never transitioned past
``pending`` because nothing ever executed them (#12439 discovery, filed from
#12380).

This module provides the two Celery tasks that close that gap:

``run_batch_job(job_id)``
    The single execution entry point. Loads the job, transitions
    pending -> running -> completed/failed, and dispatches to
    ``_execute_batch_job`` by ``job_type``. Both the manual "run now" route
    (``POST /api/batch-jobs/{job_id}/run``) and the scheduled dispatcher call
    this exact task so on-demand and cron-driven execution share one path.

``dispatch_due_batch_schedules()``
    The Celery-beat single-tick dispatcher (registered in ``celery_app.py``
    on a ``crontab(minute="*")`` beat entry). Scans every ``BatchSchedule``,
    and for each enabled schedule whose ``next_run <= now``: claims it by
    advancing ``next_run`` to the next cron occurrence BEFORE enqueueing
    (double-fire avoidance — mirrors the zrem-before-dispatch pattern in
    ``llc/scheduler/routine_scheduler.py``), then enqueues
    ``run_batch_job`` unless the referenced job is already ``running``
    (skip-if-running, so overlapping runs of a slow job are never queued
    concurrently).

Execution scope (IMPORTANT)
----------------------------
``_execute_batch_job`` is intentionally a documented no-op / 'custom' hook.
This module delivers the scheduling + execution PLUMBING only — it does NOT
fabricate real behavior for any ``BatchJobType`` (data_processing,
file_conversion, report_generation, backup). Implementing real per-job_type
work is tracked in a dedicated follow-up issue referenced from the #12439 PR.
"""

from datetime import datetime, timezone

from api.schemas_workflows import BatchJob, BatchJobStatus, BatchLogEntry
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_redis_client
from celery_app import celery_app
from services.batch_job_store import (
    NOT_CANCELLED_STATUSES,
    SCHEDULES_ALL_KEY,
    Transition,
    UnreadableRecord,
    deserialize_job,
    deserialize_schedule,
    get_job_key,
    get_job_record,
    get_schedule_key,
    serialize_schedule,
    transition_job,
)

logger = get_logger(__name__)

_REDIS_DATABASE = "main"


# =============================================================================
# No-op / custom execution hook — see module docstring "Execution scope".
# =============================================================================


def _execute_batch_job(job: BatchJob) -> dict:
    """Dispatch-by-job_type execution hook — currently a documented no-op.

    Reads ``job.job_type`` (the dispatch point real per-type handlers will
    hang off of) but returns a stub result for every type. No per-type
    behavior is fabricated here; see the #12439 follow-up issue for
    implementing data_processing / file_conversion / report_generation /
    backup / custom execution.
    """
    note = (
        f"Execution for job_type={job.job_type.value!r} is not yet implemented "
        "(custom/no-op stub, see #12439 follow-up)."
    )
    logger.info("_execute_batch_job(%s): %s", job.job_id, note)
    return {"job_type": job.job_type.value, "status": "no_op", "note": note}


# =============================================================================
# Executor task
# =============================================================================


def _log_entry(level: str, message: str) -> BatchLogEntry:
    """A BatchLogEntry stamped now; committed with its status change by ``transition_job`` (#18751)."""
    return BatchLogEntry(timestamp=datetime.now(tz=timezone.utc), level=level, message=message)


def _load_job(redis_client, job_id: str):
    """Return (job, None) or (None, error_result) for a missing record."""
    try:
        job_data = get_job_record(redis_client, get_job_key(job_id))
        if not job_data:
            logger.error("run_batch_job(%s): job not found", job_id)
            return None, {"status": "error", "reason": "job_not_found"}
        return deserialize_job(job_data), None
    except UnreadableRecord:  # an unreadable record is as good as missing
        logger.error("run_batch_job(%s): job record unreadable", job_id, exc_info=True)
        return None, {"status": "error", "reason": "job_not_found"}


# What run_batch_job returns when a transition did not apply (#18751).
_NOT_APPLIED_STATUS = {Transition.REFUSED: "cancelled", Transition.MISSING: "job_deleted"}


def _not_applied(outcome: Transition) -> dict:
    """A fresh result dict per call, so a caller mutating it cannot leak into the next task run."""
    return {"status": _NOT_APPLIED_STATUS[outcome]}


def _start_job(redis_client, job: BatchJob) -> Transition:
    """Transition to running unless cancelled (atomic, #18751); anything but APPLIED means not started."""
    started_at = datetime.now(tz=timezone.utc)
    entry = _log_entry("info", f"Job {job.job_id} started (job_type={job.job_type.value})")
    outcome = transition_job(
        redis_client, job, BatchJobStatus.running, NOT_CANCELLED_STATUSES, entry, started_at=started_at
    )
    if outcome is Transition.MISSING:
        logger.warning("run_batch_job(%s): record deleted, not started", job.job_id)
        return outcome
    if outcome is Transition.REFUSED:
        logger.info("run_batch_job(%s): cancelled, not started", job.job_id)
        return outcome
    logger.info("run_batch_job(%s): started (job_type=%s)", job.job_id, job.job_type.value)
    return outcome


def _finish_job(redis_client, job: BatchJob, status: BatchJobStatus, level: str, message: str, **fields) -> Transition:
    """Write a terminal state unless the job was cancelled; the one guard for every terminal write (#18751).

    Atomic: writes nothing and returns REFUSED when the stored record is ``cancelled``, MISSING when deleted.
    """
    completed_at = datetime.now(tz=timezone.utc)
    entry = _log_entry(level, message)
    outcome = transition_job(
        redis_client, job, status, NOT_CANCELLED_STATUSES, entry, completed_at=completed_at, **fields
    )
    if outcome is not Transition.APPLIED:
        reason = "record deleted" if outcome is Transition.MISSING else "cancelled while running"
        logger.info("run_batch_job(%s): %s, %s discarded", job.job_id, reason, status.value)
        return outcome
    logger.info("run_batch_job(%s): %s", job.job_id, status.value)
    return outcome


@celery_app.task(bind=True, name="tasks.run_batch_job")
def run_batch_job(self, job_id: str) -> dict:
    """Execute a single batch job end-to-end.

    Transitions pending -> running (sets started_at) -> completed (sets
    completed_at + result) or failed (sets completed_at + error_message).
    A job cancelled before or during the run keeps its ``cancelled`` record.
    """
    redis_client = get_redis_client(database=_REDIS_DATABASE)
    if not redis_client:
        logger.error("run_batch_job(%s): Redis unavailable", job_id)
        return {"status": "error", "reason": "redis_unavailable"}
    job, error = _load_job(redis_client, job_id)
    if error:
        return error
    outcome = _start_job(redis_client, job)  # #18751: a cancelled job is never started
    if outcome is not Transition.APPLIED:
        return _not_applied(outcome)
    try:
        result = _execute_batch_job(job)
    except Exception as exc:
        logger.error("run_batch_job(%s): failed: %s", job_id, exc, exc_info=True)
        outcome = _finish_job(
            redis_client, job, BatchJobStatus.failed, "error", f"Job {job_id} failed: {exc}", error_message=str(exc)
        )
        if outcome is not Transition.APPLIED:
            return _not_applied(outcome)
        return {"status": "failed", "error": str(exc)}
    outcome = _finish_job(
        redis_client, job, BatchJobStatus.completed, "info", f"Job {job_id} completed", progress=100, result=result
    )
    if outcome is not Transition.APPLIED:
        return _not_applied(outcome)
    return {"status": "completed", "result": result}


# =============================================================================
# Dispatcher task (Celery-beat single-tick — see celery_app.py beat_schedule)
# =============================================================================


def _decode(value) -> str:
    return value.decode("utf-8") if isinstance(value, bytes) else value


def _blocking_status(redis_client, schedule_id: str, job_id: str):
    """The running/cancelled status that blocks dispatching *job_id* (logged), else None (#18751)."""
    try:
        job_data = get_job_record(redis_client, get_job_key(job_id))
        status = deserialize_job(job_data).status if job_data else None
    except UnreadableRecord:  # an unreadable record blocks nothing, as if missing
        logger.error("dispatch_due_batch_schedules: job %s record unreadable", job_id, exc_info=True)
        status = None
    if status in (BatchJobStatus.running, BatchJobStatus.cancelled):
        logger.info(
            "dispatch_due_batch_schedules: skipping schedule %s - job %s is %s", schedule_id, job_id, status.value
        )
        return status
    return None


@celery_app.task(name="tasks.dispatch_due_batch_schedules")
def dispatch_due_batch_schedules() -> dict:
    """Scan BatchSchedule records and enqueue due ones (#12439).

    Runs every minute via a Celery-beat entry (celery_app.py). For every
    schedule with ``enabled=True`` and ``next_run <= now``: claims it by
    rewriting ``next_run`` to the schedule's next cron occurrence BEFORE
    enqueueing (double-fire avoidance — a second tick within the same
    minute, or a retried beat run, then sees ``next_run > now`` and skips),
    then enqueues ``run_batch_job`` unless the referenced job is already
    ``running`` (skip-if-running for overlaps) or ``cancelled`` (skipped and logged, #18751).
    """
    # #12439: lazy import — mirrors llc/scheduler/routine_scheduler.py's
    # croniter handling. croniter is a hard requirement in requirements.txt,
    # but startup-import-smoke deliberately runs with 29 optional deps
    # (croniter included) NOT installed to verify the app still imports; a
    # module-level `from croniter import croniter` here would be re-exported
    # via tasks/__init__.py (imported at startup for task discovery) and
    # hard-fail that check. Deferring the import to call-time — where
    # croniter IS installed in every real deployment — fixes that without
    # weakening the dependency.
    try:
        from croniter import CroniterError, croniter
    except ImportError:
        logger.warning("dispatch_due_batch_schedules: croniter not installed — schedule dispatch disabled")
        return {"dispatched": 0, "skipped_disabled": 0, "skipped_running": 0, "skipped_cancelled": 0, "not_due": 0}

    redis_client = get_redis_client(database=_REDIS_DATABASE)
    if not redis_client:
        logger.warning("dispatch_due_batch_schedules: Redis unavailable")
        return {"dispatched": 0, "skipped_disabled": 0, "skipped_running": 0, "skipped_cancelled": 0, "not_due": 0}

    now = datetime.now(tz=timezone.utc)
    schedule_ids = redis_client.smembers(SCHEDULES_ALL_KEY)

    dispatched = skipped_disabled = skipped_running = skipped_cancelled = not_due = 0

    for raw_id in schedule_ids:
        schedule_id = _decode(raw_id)
        schedule_key = get_schedule_key(schedule_id)
        schedule_data = redis_client.get(schedule_key)
        if not schedule_data:
            continue

        schedule = deserialize_schedule(schedule_data)

        if not schedule.enabled:
            skipped_disabled += 1
            continue

        if schedule.next_run > now:
            not_due += 1
            continue

        try:
            schedule.next_run = croniter(schedule.cron_expression, now).get_next(datetime)
        except (CroniterError, ValueError) as exc:
            logger.warning(
                "dispatch_due_batch_schedules: invalid cron_expression %r for schedule %s: %s",
                schedule.cron_expression,
                schedule_id,
                exc,
            )
            continue
        # Claim BEFORE enqueue — persists the advanced next_run so a
        # concurrent/duplicate tick observes it as no-longer-due.
        redis_client.set(schedule_key, serialize_schedule(schedule))

        blocked = _blocking_status(redis_client, schedule_id, schedule.job_id)
        if blocked:
            skipped_running += blocked == BatchJobStatus.running
            skipped_cancelled += blocked == BatchJobStatus.cancelled
            continue

        run_batch_job.delay(schedule.job_id)
        dispatched += 1

    logger.info(
        "dispatch_due_batch_schedules: dispatched=%d skipped_disabled=%d skipped_running=%d "
        "skipped_cancelled=%d not_due=%d",
        dispatched,
        skipped_disabled,
        skipped_running,
        skipped_cancelled,
        not_due,
    )
    return {
        "dispatched": dispatched,
        "skipped_disabled": skipped_disabled,
        "skipped_running": skipped_running,
        "skipped_cancelled": skipped_cancelled,
        "not_due": not_due,
    }
