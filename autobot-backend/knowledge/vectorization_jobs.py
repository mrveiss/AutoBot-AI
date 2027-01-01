# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Single-fact vectorization jobs on the one progress tracker (#17268, #24215).

A job is a progress snapshot of ``TaskExecutionTracker``: ``status`` and the percentage are the
tracker's own, and the job's facts (fact_id, started_at, completed_at, error, result, retry_of,
retried_by) are its ``details``. The snapshot lives for ``JOB_TTL_SECONDS``.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any, Dict, List

from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure
from constants.ttl_constants import TTL_1_HOUR
from knowledge.search_filters import parse_fact_metadata
from knowledge.vector_membership import VECTOR_STORE_UNREACHABLE, vectorized_flags
from task_execution_tracker import get_task_tracker

logger = get_logger(__name__)

OPERATION_TYPE = "knowledge_vectorization"
JOB_TTL_SECONDS = TTL_1_HOUR

Job = Dict[str, Any]


def _now() -> str:
    return datetime.now(tz=timezone.utc).isoformat()


def new_job(job_id: str, fact_id: str, retry_of: str | None = None) -> Job:
    """A pending job; *retry_of* names the job this one repeats."""
    job = {
        "job_id": job_id,
        "fact_id": fact_id,
        "status": "pending",
        "progress": 0,
        "started_at": _now(),
        "completed_at": None,
        "error": None,
        "result": None,
    }
    if retry_of:
        job["retry_of"] = retry_of
    return job


async def record_job(job: Job) -> bool:
    """Write *job* to the tracker; ``False`` when it could not be stored."""
    return await get_task_tracker().update_progress(
        job["job_id"],
        job["progress"],
        details=job,
        operation_type=OPERATION_TYPE,
        name="Knowledge vectorization",
        status=job["status"],
        ttl_seconds=JOB_TTL_SECONDS,
    )


def _job_of(snapshot: Dict[str, Any]) -> Job:
    """The job in *snapshot*; the tracker's status and percentage are the ones that count."""
    progress = snapshot["progress"]
    return {**progress["details"], "status": snapshot["status"], "progress": progress["progress_percent"]}


async def load_job(job_id: str) -> Job | None:
    """The job *job_id*, or ``None``: a snapshot of another operation type is not a job."""
    snapshot = await get_task_tracker().read_progress(job_id)
    if snapshot is None or snapshot.get("operation_type") != OPERATION_TYPE:
        return None
    return _job_of(snapshot)


async def failed_jobs() -> List[Job]:
    """The failed jobs that no retry has since resolved."""
    snapshots = await get_task_tracker().list_progress(OPERATION_TYPE)
    jobs = [_job_of(snapshot) for snapshot in snapshots]
    return [job for job in jobs if job["status"] == "failed" and not job.get("retried_by")]


async def delete_job(job_id: str) -> bool:
    """Remove one job record; ``False`` when there is no such job."""
    if await load_job(job_id) is None:
        return False
    return await get_task_tracker().delete_progress(job_id)


async def clear_failed_jobs() -> int:
    """Remove the records of the failed jobs; the number removed."""
    tracker = get_task_tracker()
    return sum([await tracker.delete_progress(job["job_id"]) for job in await failed_jobs()])


async def flush_pending_vectors(kb_instance) -> None:
    """Put buffered vectors into the store, so a status request after a finished job sees them (#24215).

    The flush replaces the KB epoch once for the whole batch, so cached status answers go with it.
    """
    buffer = getattr(kb_instance, "_write_buffer", None)
    if buffer is not None and buffer.stopped is False:
        await buffer.flush_now()


async def _get_fact_content(kb_instance, fact_id: str) -> tuple:
    """``(content, metadata)`` of a stored fact; ``ValueError`` when it is missing or malformed (#18220)."""
    fact_hash = await asyncio.to_thread(kb_instance.redis_client.hgetall, f"fact:{fact_id}")

    if not fact_hash:
        raise ValueError(f"Fact {fact_id} not found in knowledge base")

    content = (
        fact_hash.get("content", "")
        if isinstance(fact_hash.get("content"), str)
        else fact_hash.get("content", b"").decode("utf-8")
    )

    metadata = parse_fact_metadata(fact_id, fact_hash.get("metadata", "{}"), strict=True)  # #18220
    if metadata is None:
        raise ValueError(f"Fact {fact_id} has non-object metadata")

    return content, metadata


async def _check_already_vectorized(kb_instance, fact_id: str) -> bool | None:
    """What the status route answers, uncached; ``None`` when the vector store cannot say."""
    flags = await vectorized_flags(kb_instance, [fact_id])
    return None if flags is None else flags[0]


async def _resolve_retried(job: Job) -> None:
    """Mark every earlier job of this retry chain, so none of them is listed as failed (#24215)."""
    earlier, seen = job.get("retry_of"), set()
    while earlier and earlier not in seen:
        seen.add(earlier)
        original = await load_job(earlier)
        if original is None:
            return
        original["retried_by"] = job["job_id"]
        await record_job(original)
        earlier = original.get("retry_of")


async def _complete(job: Job, result: Dict[str, Any]) -> None:
    job.update({"status": "completed", "progress": 100, "completed_at": _now(), "result": result})
    await record_job(job)
    await _resolve_retried(job)


async def _skip_vectorized(job: Job) -> None:
    fact_id = job["fact_id"]
    logger.info("Fact %s already vectorized, skipping (use force=true to re-vectorize)", fact_id)
    message = "Fact already vectorized"
    await _complete(job, {"status": "skipped", "message": message, "fact_id": fact_id, "vector_indexed": True})


async def _fail(job: Job, progress: int, error: str, result: Dict[str, Any] | None = None) -> None:
    job.update({"status": "failed", "progress": progress, "completed_at": _now(), "error": error, "result": result})
    await record_job(job)


async def _nothing_to_do(kb_instance, job: Job) -> bool:
    """End a job whose fact has its vector, or whose state is unknown: nothing is embedded on a guess."""
    vectorized = await _check_already_vectorized(kb_instance, job["fact_id"])
    if vectorized is None:
        await _fail(job, 30, VECTOR_STORE_UNREACHABLE)
    elif vectorized:
        await _skip_vectorized(job)
    return vectorized is not False


async def _perform_vectorization(kb_instance, job: Job) -> None:
    """Vectorize the job's fact and record how it ended."""
    fact_id = job["fact_id"]
    result = await kb_instance.vectorize_existing_fact(fact_id=fact_id)

    if result.get("status") == "success" and result.get("vector_indexed"):
        await flush_pending_vectors(kb_instance)
        logger.info("Successfully vectorized fact %s in job %s", fact_id, job["job_id"])
        await _complete(job, result)
        return

    error = result.get("message", "Unknown error")
    logger.error("Failed to vectorize fact %s in job %s: %s", fact_id, job["job_id"], error)
    await _fail(job, 90, error, result)


async def _advance(job: Job, progress: int) -> None:
    job.update({"status": "processing", "progress": progress})
    await record_job(job)


async def run_vectorization_job(kb_instance, job: Job, force: bool = False) -> None:
    """Background task: vectorize the job's fact, recording each step on the same job."""
    fact_id = job["fact_id"]
    try:
        await _advance(job, 10)
        logger.info("Started vectorization job %s for fact %s", job["job_id"], fact_id)
        await _get_fact_content(kb_instance, fact_id)
        await _advance(job, 30)

        if not force and await _nothing_to_do(kb_instance, job):
            return

        await _advance(job, 50)
        await _perform_vectorization(kb_instance, job)

    except Exception as exc:
        error_msg = "Vectorization did not succeed"
        logger.error("Error in vectorization job %s for fact %s: %s", job["job_id"], fact_id, describe_failure(exc))
        await _fail(job, 0, error_msg)
