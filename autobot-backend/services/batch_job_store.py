# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Shared Redis key helpers + serializers for BatchJob / BatchSchedule (#12439).

Factored out of ``api/batch_jobs.py`` (which previously kept these helpers
private) so the API layer and the Celery executor/dispatcher tasks
(``tasks/batch_job_tasks.py``) read and write the exact same Redis records
through ONE canonical serializer instead of two copies that could drift.

Key layout (unchanged from the original api/batch_jobs.py implementation):
    batch:job:{job_id}        -> BatchJob JSON
    batch:jobs:all            -> set of job_id
    batch:logs:{job_id}       -> list of BatchLogEntry JSON (RPUSH order)
    batch:schedule:{id}       -> BatchSchedule JSON
    batch:schedules:all       -> set of schedule_id
"""

import json
from datetime import datetime, timezone
from enum import Enum

from redis.exceptions import WatchError

from api.schemas_workflows import BatchJob, BatchJobStatus, BatchLogEntry, BatchSchedule
from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

JOBS_ALL_KEY = "batch:jobs:all"
SCHEDULES_ALL_KEY = "batch:schedules:all"


def get_job_key(job_id: str) -> str:
    """Redis key for a single job's record."""
    return f"batch:job:{job_id}"


def get_schedule_key(schedule_id: str) -> str:
    """Redis key for a single schedule's record."""
    return f"batch:schedule:{schedule_id}"


def get_logs_key(job_id: str) -> str:
    """Redis key for a job's execution log list."""
    return f"batch:logs:{job_id}"


def serialize_job(job: BatchJob) -> str:
    """Serialize a BatchJob to JSON string."""
    return job.model_dump_json()


def deserialize_job(data: str | bytes) -> BatchJob:
    """Deserialize a BatchJob from a JSON string or bytes (raw Redis GET)."""
    if isinstance(data, bytes):
        data = data.decode("utf-8")
    return BatchJob(**json.loads(data))


def serialize_schedule(schedule: BatchSchedule) -> str:
    """Serialize a BatchSchedule to JSON string."""
    return schedule.model_dump_json()


def deserialize_schedule(data: str | bytes) -> BatchSchedule:
    """Deserialize a BatchSchedule from a JSON string or bytes (raw Redis GET)."""
    if isinstance(data, bytes):
        data = data.decode("utf-8")
    return BatchSchedule(**json.loads(data))


ACTIVE_STATUSES = (BatchJobStatus.pending, BatchJobStatus.running)
NOT_CANCELLED_STATUSES = tuple(s for s in BatchJobStatus if s != BatchJobStatus.cancelled)

# Attempts before a status transition gives up on a record that keeps changing under it.
_CAS_ATTEMPTS = env_int_clamped("AUTOBOT_BATCH_JOB_CAS_ATTEMPTS", 5, 1, 50)


class Transition(str, Enum):
    """Outcome of a status transition: written, refused by the stored status, or record gone."""

    APPLIED = "applied"
    REFUSED = "refused"
    MISSING = "missing"


def _set_if_status(redis_client, key: str, allowed_from, status: BatchJobStatus, fields: dict):
    """One WATCH/MULTI attempt: move the STORED record to *status* only while its status is in *allowed_from*.

    Returns ``(Transition, record)``; *record* is the record written (or the one that refused). The write
    is built from the record read inside the WATCH, so a concurrent change to another field is kept.
    Raises ``WatchError`` when the record changed between the read and the write.
    """
    with redis_client.pipeline() as pipe:
        pipe.watch(key)
        raw = pipe.get(key)
        if not raw:
            return Transition.MISSING, None
        try:
            current = deserialize_job(raw)
        except ValueError:  # json / pydantic validation / utf-8: a record that cannot be read is not transitionable
            logger.error("batch job record %s is corrupt; transition skipped", key, exc_info=True)
            return Transition.MISSING, None
        if current.status not in allowed_from:
            return Transition.REFUSED, current
        updated = current.model_copy(update={"status": status, **fields})
        pipe.multi()
        pipe.set(key, serialize_job(updated))
        pipe.execute()
    return Transition.APPLIED, updated


def transition_job(redis_client, job: BatchJob, status: BatchJobStatus, allowed_from, **fields) -> Transition:
    """Atomically move *job* to *status* only if its STORED status is in *allowed_from* (#18751).

    The one compare-and-set for every status write, so a cancel and the executor cannot overwrite
    each other between a read and a write. On APPLIED *job* carries the new state; on REFUSED or
    MISSING (record deleted) nothing is written and *job* is untouched.
    """
    for _ in range(_CAS_ATTEMPTS):
        try:
            outcome, written = _set_if_status(redis_client, get_job_key(job.job_id), allowed_from, status, fields)
        except WatchError:
            continue
        if outcome is Transition.APPLIED:
            for name in ("status", *fields):
                setattr(job, name, getattr(written, name))
        return outcome
    raise RuntimeError(f"batch job {job.job_id}: status transition lost {_CAS_ATTEMPTS} compare-and-set races")


def cancel_job(redis_client, job: BatchJob) -> BatchJob | None:
    """Mark *job* cancelled and log it. Non-destructive: the job record, index entries and logs stay (#18751).

    Only an active (pending/running) job is cancelled, atomically; a job already terminal in the
    store is returned as stored, unchanged. ``None`` means the record no longer exists.
    """
    now = datetime.now(tz=timezone.utc)
    outcome = transition_job(redis_client, job, BatchJobStatus.cancelled, ACTIVE_STATUSES, completed_at=now)
    if outcome is Transition.MISSING:
        return None
    if outcome is Transition.APPLIED:
        entry = BatchLogEntry(timestamp=now, level="info", message=f"Job {job.job_id} cancelled")
        redis_client.rpush(get_logs_key(job.job_id), entry.model_dump_json())
    raw = redis_client.get(get_job_key(job.job_id))  # the stored record, not the caller's possibly stale copy
    if not raw:
        return None
    try:
        return deserialize_job(raw)
    except ValueError:  # a record that cannot be read is treated as gone, as in _set_if_status
        logger.error("batch job record %s is corrupt after cancel", job.job_id, exc_info=True)
        return None
