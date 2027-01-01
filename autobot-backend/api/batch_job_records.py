# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The Redis work behind the batch job, template and schedule routes (#24525).

Synchronous, like the store and ownership code it calls (the worker shares both):
``api/batch_jobs.py`` runs each function in a thread.
"""

import json

from fastapi import HTTPException

from api.schemas_workflows import BatchJob, BatchJobStatus, BatchLogEntry, BatchSchedule, BatchTemplate
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value
from services import batch_job_ownership as ownership
from services.batch_job_store import (
    UnreadableRecord,
    deserialize_job,
    get_job_key,
    get_job_record,
    get_job_records,
    get_logs_key,
    get_schedule_key,
    replace_schedule,
    serialize_job,
)

logger = get_logger(__name__)


def get_template_key(template_id: str) -> str:
    """Generate Redis key for template data"""
    return f"batch:template:{template_id}"


def require_owned(redis_client, found, namespace, label: str, entity_id: str, user: dict) -> None:
    """404 unless *found*, then the ownership check; every job/template/schedule route's guard (#744)."""
    if not found:
        raise HTTPException(status_code=404, detail=f"{label} {entity_id} not found")
    ownership.require_access(redis_client, namespace, entity_id, user, label)


def require_job(redis_client, job_id: str, user: dict) -> None:
    """404 unless the job's record exists and the caller may access it; the record is not read."""
    found = redis_client.exists(get_job_key(job_id))
    require_owned(redis_client, found, ownership.JOBS, "Job", job_id, user)


def _parse_job(job_key: str, job_data) -> BatchJob | None:
    """The job, or None when absent or (logged) unreadable, bad utf-8 included (#18751)."""
    try:
        return deserialize_job(job_data) if job_data else None
    except UnreadableRecord:
        logger.error("batch job record %s is unreadable", job_key, exc_info=True)
        return None


def read_job(redis_client, job_key: str) -> BatchJob | None:
    """GET and parse one job record."""
    try:
        job_data = get_job_record(redis_client, job_key)
    except UnreadableRecord:
        logger.error("batch job record %s is unreadable", job_key, exc_info=True)
        return None
    return _parse_job(job_key, job_data)


def load_owned_job(redis_client, job_id: str, user: dict):
    """The ``(key, BatchJob)`` of a job the caller may access (404 when absent or unreadable, ownership-checked)."""
    job_key = get_job_key(job_id)
    job = read_job(redis_client, job_key)
    require_owned(redis_client, job, ownership.JOBS, "Job", job_id, user)  # unreadable: 404, as for a missing record
    return job_key, job


def _visible(redis_client, kind: str, user: dict) -> list[str]:
    """The ids of one kind that the caller may see."""
    return ownership.visible_ids(redis_client, kind, redis_client.smembers(f"batch:{kind}:all"), user)


def read_jobs(redis_client, user: dict) -> list[BatchJob]:
    """Every readable job the caller may see, fetched with one MGET."""
    keys = [get_job_key(job_id) for job_id in _visible(redis_client, ownership.JOBS, user)]
    records = zip(keys, get_job_records(redis_client, keys))
    return [job for key, raw in records if (job := _parse_job(key, raw)) is not None]


def delete_job(redis_client, job_id: str, user: dict) -> None:
    """Cancel and delete a job; an owner can delete an unreadable record too (#744, #18751)."""
    job_key = get_job_key(job_id)
    require_job(redis_client, job_id, user)
    job = read_job(redis_client, job_key)  # None when unreadable: not provably running, so deleted as not running
    if job is not None and job.status == BatchJobStatus.running:
        job.status = BatchJobStatus.cancelled
        redis_client.set(job_key, serialize_job(job))

    redis_client.delete(job_key)
    redis_client.srem("batch:jobs:all", job_id)
    ownership.forget_owner(redis_client, ownership.JOBS, job_id)
    redis_client.zrem("batch:jobs:created", job_id)

    redis_client.delete(get_logs_key(job_id))


def read_job_logs(redis_client, job_id: str, user: dict) -> list[BatchLogEntry]:
    """The execution log of a job the caller may access."""
    require_job(redis_client, job_id, user)
    entries = redis_client.lrange(get_logs_key(job_id), 0, -1)
    return [BatchLogEntry(**json.loads(decode_redis_value(entry))) for entry in entries]


def _read_records(redis_client, kind: str, key_of, model, user: dict) -> list:
    """Every stored template or schedule the caller may see, fetched with one MGET."""
    keys = [key_of(record_id) for record_id in _visible(redis_client, kind, user)]
    stored = redis_client.mget(keys) if keys else []
    return [model(**json.loads(decode_redis_value(raw))) for raw in stored if raw]


def read_templates(redis_client, user: dict) -> list[BatchTemplate]:
    """The templates the caller may see."""
    return _read_records(redis_client, ownership.TEMPLATES, get_template_key, BatchTemplate, user)


def read_schedules(redis_client, user: dict) -> list[BatchSchedule]:
    """The schedules the caller may see."""
    return _read_records(redis_client, ownership.SCHEDULES, get_schedule_key, BatchSchedule, user)


def load_owned_template(redis_client, template_id: str, user: dict) -> BatchTemplate:
    """One template the caller may access."""
    data = redis_client.get(get_template_key(template_id))
    require_owned(redis_client, data, ownership.TEMPLATES, "Template", template_id, user)
    return BatchTemplate(**json.loads(decode_redis_value(data)))


def load_owned_schedule(redis_client, schedule_id: str, user: dict) -> BatchSchedule:
    """One schedule the caller may access."""
    data = redis_client.get(get_schedule_key(schedule_id))
    require_owned(redis_client, data, ownership.SCHEDULES, "Schedule", schedule_id, user)
    return BatchSchedule(**json.loads(decode_redis_value(data)))


def update_schedule(redis_client, schedule_id: str, user: dict, change) -> BatchSchedule:
    """Apply *change* to a schedule the caller may access; 404 when it is gone, also mid-update."""
    load_owned_schedule(redis_client, schedule_id, user)
    schedule = replace_schedule(redis_client, schedule_id, change)
    if schedule is None:
        raise HTTPException(status_code=404, detail=f"Schedule {schedule_id} not found")
    return schedule


def _delete_record(redis_client, kind: str, key: str, record_id: str, label: str, user: dict) -> None:
    """Delete an owned template or schedule with its index and owner entries."""
    require_owned(redis_client, redis_client.exists(key), kind, label, record_id, user)
    redis_client.delete(key)
    redis_client.srem(f"batch:{kind}:all", record_id)
    ownership.forget_owner(redis_client, kind, record_id)


def delete_template(redis_client, template_id: str, user: dict) -> None:
    """Delete a template the caller may access."""
    key = get_template_key(template_id)
    _delete_record(redis_client, ownership.TEMPLATES, key, template_id, "Template", user)


def delete_schedule(redis_client, schedule_id: str, user: dict) -> None:
    """Delete a schedule the caller may access."""
    key = get_schedule_key(schedule_id)
    _delete_record(redis_client, ownership.SCHEDULES, key, schedule_id, "Schedule", user)
