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
import os
from datetime import datetime, timezone

from redis.exceptions import WatchError

from api.schemas_workflows import BatchJob, BatchJobStatus, BatchLogEntry, BatchSchedule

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
_CAS_ATTEMPTS = int(os.environ.get("AUTOBOT_BATCH_JOB_CAS_ATTEMPTS", "5"))


def _set_if_status(redis_client, key: str, allowed_from, payload: str) -> bool:
    """One WATCH/MULTI attempt: SET *payload* only while the stored status is in *allowed_from*.

    Raises ``WatchError`` when the record changed between the read and the write.
    """
    with redis_client.pipeline() as pipe:
        pipe.watch(key)
        raw = pipe.get(key)
        if not raw or deserialize_job(raw).status not in allowed_from:
            return False
        pipe.multi()
        pipe.set(key, payload)
        pipe.execute()
    return True


def transition_job(redis_client, job: BatchJob, status: BatchJobStatus, allowed_from, **fields) -> bool:
    """Atomically move *job* to *status* only if its STORED status is in *allowed_from* (#18751).

    The one compare-and-set for every status write, so a cancel and the executor cannot overwrite
    each other between a read and a write. On success *job* carries the new state; on refusal
    nothing is written and *job* is untouched.
    """
    updated = job.model_copy(update={"status": status, **fields})
    for _ in range(_CAS_ATTEMPTS):
        try:
            won = _set_if_status(redis_client, get_job_key(job.job_id), allowed_from, serialize_job(updated))
        except WatchError:
            continue
        if won:
            for name in ("status", *fields):
                setattr(job, name, getattr(updated, name))
        return won
    raise RuntimeError(f"batch job {job.job_id}: status transition lost {_CAS_ATTEMPTS} compare-and-set races")


def cancel_job(redis_client, job: BatchJob) -> BatchJob:
    """Mark *job* cancelled and log it. Non-destructive: the job record, index entries and logs stay (#18751).

    Only an active (pending/running) job is cancelled, atomically; a job already terminal in the
    store is returned as stored, unchanged.
    """
    now = datetime.now(tz=timezone.utc)
    if not transition_job(redis_client, job, BatchJobStatus.cancelled, ACTIVE_STATUSES, completed_at=now):
        raw = redis_client.get(get_job_key(job.job_id))
        return deserialize_job(raw) if raw else job
    entry = BatchLogEntry(timestamp=now, level="info", message=f"Job {job.job_id} cancelled")
    redis_client.rpush(get_logs_key(job.job_id), entry.model_dump_json())
    return job
