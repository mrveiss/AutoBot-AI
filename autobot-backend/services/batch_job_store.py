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


TERMINAL_STATUSES = (BatchJobStatus.completed, BatchJobStatus.failed, BatchJobStatus.cancelled)


def is_cancelled(redis_client, job_id: str) -> bool:
    """True when the stored record of *job_id* is cancelled; the executor checks this to stop (#18751)."""
    raw = redis_client.get(get_job_key(job_id))
    return bool(raw) and deserialize_job(raw).status == BatchJobStatus.cancelled


def cancel_job(redis_client, job: BatchJob) -> BatchJob:
    """Mark *job* cancelled and log it. Non-destructive: the job record, index entries and logs stay (#18751).

    A job already in a terminal state is returned unchanged.
    """
    if job.status in TERMINAL_STATUSES:
        return job
    job.status = BatchJobStatus.cancelled
    job.completed_at = datetime.now(tz=timezone.utc)
    redis_client.set(get_job_key(job.job_id), serialize_job(job))
    entry = BatchLogEntry(timestamp=job.completed_at, level="info", message=f"Job {job.job_id} cancelled")
    redis_client.rpush(get_logs_key(job.job_id), entry.model_dump_json())
    return job
