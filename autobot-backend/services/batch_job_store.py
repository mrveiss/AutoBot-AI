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
from autobot_shared.redis_utils import decode_redis_value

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


class UnreadableRecord(ValueError):
    """A stored job record that cannot be decoded into a BatchJob: callers treat it as missing (#18751)."""


def deserialize_job(data: str | bytes) -> BatchJob:
    """Deserialize a BatchJob from a JSON string or bytes (raw Redis GET).

    Raises ``UnreadableRecord`` for bad utf-8, malformed JSON, a non-object value or a schema mismatch.
    """
    try:
        data = decode_redis_value(data)
        return BatchJob(**json.loads(data))
    except (ValueError, TypeError) as exc:  # JSONDecodeError, UnicodeDecodeError, ValidationError are ValueErrors
        raise UnreadableRecord(f"unreadable batch job record: {exc}") from exc


def get_job_record(redis_client, key: str):
    """GET a job record; a decode_responses client's UnicodeDecodeError on bad utf-8 is UnreadableRecord (#18751)."""
    try:
        return redis_client.get(key)
    except UnicodeDecodeError as exc:  # redis-py Encoder.decode, re-raised as is by read_response
        raise UnreadableRecord(f"unreadable batch job record: {exc}") from exc


def _record_or_none(redis_client, key: str):
    """One GET that answers None, logged, for a record that cannot be decoded."""
    try:
        return get_job_record(redis_client, key)
    except UnreadableRecord:
        logger.error("batch job record %s is unreadable", key, exc_info=True)
        return None


def get_job_records(redis_client, keys: list) -> list:
    """MGET job records. One undecodable record reads as None and does not fail the others (#18751)."""
    try:
        return redis_client.mget(keys) if keys else []
    except UnicodeDecodeError:  # decode_responses client: read one by one to find the bad record
        return [_record_or_none(redis_client, key) for key in keys]


def serialize_schedule(schedule: BatchSchedule) -> str:
    """Serialize a BatchSchedule to JSON string."""
    return schedule.model_dump_json()


def deserialize_schedule(data: str | bytes) -> BatchSchedule:
    """Deserialize a BatchSchedule from a JSON string or bytes (raw Redis GET)."""
    data = decode_redis_value(data)
    return BatchSchedule(**json.loads(data))


def replace_schedule(redis_client, schedule_id: str, change) -> BatchSchedule | None:
    """Apply *change* to the STORED schedule in one WATCH/MULTI; None when it no longer exists (#24525).

    A write or delete by someone else between the read and the write starts over on the fresh record.
    """
    key = get_schedule_key(schedule_id)
    for _ in range(_CAS_ATTEMPTS):
        try:
            with redis_client.pipeline() as pipe:
                pipe.watch(key)
                raw = pipe.get(key)
                if not raw:
                    return None
                schedule = deserialize_schedule(raw)
                change(schedule)
                pipe.multi()
                pipe.set(key, serialize_schedule(schedule), xx=True)
                pipe.execute()
            return schedule
        except WatchError:
            continue
    raise RuntimeError(f"batch schedule {schedule_id}: lost {_CAS_ATTEMPTS} compare-and-set races")


ACTIVE_STATUSES = (BatchJobStatus.pending, BatchJobStatus.running)
NOT_CANCELLED_STATUSES = tuple(s for s in BatchJobStatus if s != BatchJobStatus.cancelled)

# Attempts before a compare-and-set gives up on a record that keeps changing under it.
_CAS_ATTEMPTS = env_int_clamped("AUTOBOT_BATCH_JOB_CAS_ATTEMPTS", 5, 1, 50)


class Transition(str, Enum):
    """Outcome of a status transition: written, refused by the stored status, or record gone."""

    APPLIED = "applied"
    REFUSED = "refused"
    MISSING = "missing"


def _set_if_status(redis_client, key: str, allowed_from, status: BatchJobStatus, fields: dict, log_entry=None):
    """One WATCH/MULTI attempt: move the STORED record to *status* only while its status is in *allowed_from*.

    Returns ``(Transition, record)``; *record* is the record written (or the one that refused). The write
    is built from the record read inside the WATCH, so a concurrent change to another field is kept.
    *log_entry* is appended to the job's log in the same MULTI: both the status and its log land, or neither.
    Raises ``WatchError`` when the record changed between the read and the write.
    """
    with redis_client.pipeline() as pipe:
        pipe.watch(key)
        try:
            raw = get_job_record(pipe, key)
            if not raw:
                return Transition.MISSING, None
            current = deserialize_job(raw)
        except UnreadableRecord:  # a record that cannot be read is not transitionable
            logger.error("batch job record %s is corrupt; transition skipped", key, exc_info=True)
            return Transition.MISSING, None
        if current.status not in allowed_from:
            return Transition.REFUSED, current
        updated = current.model_copy(update={"status": status, **fields})
        pipe.multi()
        pipe.set(key, serialize_job(updated))
        if log_entry is not None:
            pipe.rpush(get_logs_key(current.job_id), log_entry.model_dump_json())
        pipe.execute()
    return Transition.APPLIED, updated


def transition_job(
    redis_client, job: BatchJob, status: BatchJobStatus, allowed_from, log_entry: BatchLogEntry | None = None, **fields
) -> Transition:
    """Atomically move *job* to *status* only if its STORED status is in *allowed_from* (#18751).

    *log_entry*, when given, is committed in the same transaction as the status change.

    The one compare-and-set for every status write, so a cancel and the executor cannot overwrite
    each other between a read and a write. On APPLIED *job* carries the new state; on REFUSED or
    MISSING (record deleted) nothing is written and *job* is untouched.
    """
    for _ in range(_CAS_ATTEMPTS):
        try:
            outcome, written = _set_if_status(
                redis_client, get_job_key(job.job_id), allowed_from, status, fields, log_entry
            )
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
    entry = BatchLogEntry(timestamp=now, level="info", message=f"Job {job.job_id} cancelled")
    outcome = transition_job(redis_client, job, BatchJobStatus.cancelled, ACTIVE_STATUSES, entry, completed_at=now)
    if outcome is Transition.MISSING:
        return None
    try:
        raw = get_job_record(redis_client, get_job_key(job.job_id))  # the stored record, not the caller's stale copy
        return deserialize_job(raw) if raw else None
    except UnreadableRecord:  # treated as gone, as in _set_if_status
        logger.error("batch job record %s is corrupt after cancel", job.job_id, exc_info=True)
        return None
