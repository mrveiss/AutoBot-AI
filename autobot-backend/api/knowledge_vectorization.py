# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Knowledge Base Vectorization API endpoints for vector embedding management."""

import asyncio
import hashlib
import json
import time
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from typing import List
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from redis.exceptions import RedisError

from api.knowledge_readable_ids import readable_fact_ids
from auth_middleware import check_admin_permission, get_current_user
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value
from autobot_shared.time_utils import utc_timestamp
from background_vectorization import get_background_vectorizer
from exceptions import InternalError
from knowledge.own_store import explorer_view
from knowledge.pipeline.base import PipelineContext
from knowledge.pipeline.cognifiers.context_generator import ContextGeneratorCognifier
from knowledge.pipeline.models.chunk import ProcessedChunk
from knowledge.quarantine import without_quarantine
from knowledge.schemas.vectorization import (
    BackgroundVectorizationResponse,
    BatchVectorizeRequest,
    ClearFailedJobsResponse,
    DeleteJobResponse,
    FailedJobsResponse,
    ReindexWithContextRequest,
    ReindexWithContextResponse,
    ReindexWithContextStatusResponse,
    RetryJobResponse,
    VectorizationStatusPollResponse,
    VectorizationStatusResponse,
    VectorizeDocumentsResponse,
    VectorizeFactJobResponse,
    VectorizeFactsResponse,
    VectorizeJobStatusResponse,
)
from knowledge.search_filters import parse_fact_metadata
from knowledge.vector_membership import vectorized_ids
from knowledge_factory import get_or_create_knowledge_base
from type_defs.common import Metadata
from utils.async_chromadb_client import get_async_chromadb_client
from utils.chroma_paging import gather_pages

# Set up logging
logger = get_logger(__name__)

router = APIRouter(tags=["knowledge_vectorization"])


# ===== HELPER FUNCTIONS FOR BATCH VECTORIZATION STATUS =====


async def _vectorized_ids_from_vector_store(kb_instance, fact_ids: List[str]) -> set | None:
    """Ask ChromaDB which of *fact_ids* actually have a vector (#12733).

    #15663: the implementation moved to ``knowledge.vector_membership`` so the
    background reconciler answers this question the same way this endpoint does.
    Two components deciding "is it vectorized" by different means is how the
    indicator and the repair loop drifted apart in the first place.
    """
    return await vectorized_ids(kb_instance, fact_ids)


async def _execute_pipeline_exists_check(kb_instance, vector_keys: List[str]) -> list:
    """One Redis EXISTS per key, in one pipeline (#620)."""
    pipeline = kb_instance.redis_client.pipeline()
    for vector_key in vector_keys:
        pipeline.exists(vector_key)
    return await asyncio.to_thread(pipeline.execute)


def _build_status_map(
    fact_ids: List[str],
    exists_results: list,
    include_dimensions: bool,
    kb_instance,
) -> tuple:
    """``(statuses by fact id, vectorized count)`` from the existence results (#620)."""
    statuses = {}
    vectorized_count = 0

    for i, fact_id in enumerate(fact_ids):
        exists = bool(exists_results[i])

        if exists:
            vectorized_count += 1
            status_entry = {"vectorized": True}

            if include_dimensions:
                dimensions = getattr(kb_instance, "embedding_dimensions", 768)
                status_entry["dimensions"] = dimensions

            statuses[fact_id] = status_entry
        else:
            statuses[fact_id] = {"vectorized": False}

    return statuses, vectorized_count


def _calculate_vectorization_summary(total_checked: int, vectorized_count: int) -> dict:
    """Summary statistics of one batch (#620)."""
    not_vectorized_count = total_checked - vectorized_count
    vectorization_percentage = (vectorized_count / total_checked * 100) if total_checked > 0 else 0.0

    return {
        "total_checked": total_checked,
        "vectorized": vectorized_count,
        "not_vectorized": not_vectorized_count,
        "vectorization_percentage": round(vectorization_percentage, 2),
    }


def _generate_cache_key(fact_ids: List[str]) -> str:
    """A deterministic key for a set of fact ids."""
    sorted_ids = sorted(fact_ids)
    ids_str = ",".join(sorted_ids)
    return hashlib.md5(ids_str.encode(), usedforsecurity=False).hexdigest()


async def _check_vectorization_batch_internal(
    kb_instance, fact_ids: List[str], include_dimensions: bool = False
) -> Metadata:
    """
    Internal helper to check vectorization status for multiple facts using Redis pipeline.

    Issue #620: Refactored to use extracted helper methods.

    Args:
        kb_instance: KnowledgeBase instance
        fact_ids: List of fact IDs to check
        include_dimensions: Whether to include vector dimensions in response

    Returns:
        Dict with statuses and summary statistics
    """
    start_time = time.time()
    vector_keys = [f"llama_index/vector_{fact_id}" for fact_id in fact_ids]

    try:
        # #12733: prefer the vector store's own membership over the Redis-side
        # flag, so the indicator cannot drift from reality.
        # #15663: named ``in_vector_store`` rather than ``vectorized_ids``, which
        # would shadow the imported helper of that name for the rest of the scope.
        in_vector_store = await _vectorized_ids_from_vector_store(kb_instance, fact_ids)
        if in_vector_store is None:
            # Vector store unreachable — fall back to the legacy Redis flags
            # rather than claiming nothing is vectorized.
            results = await _execute_pipeline_exists_check(kb_instance, vector_keys)
        else:
            results = [fact_id in in_vector_store for fact_id in fact_ids]

        # Build status map (Issue #620: uses helper)
        statuses, vectorized_count = _build_status_map(fact_ids, results, include_dimensions, kb_instance)

        # Calculate summary (Issue #620: uses helper)
        summary = _calculate_vectorization_summary(len(fact_ids), vectorized_count)
        check_time_ms = (time.time() - start_time) * 1000

        return {
            "statuses": statuses,
            "summary": summary,
            "check_time_ms": round(check_time_ms, 2),
        }

    except Exception as e:
        logger.error("Error checking vectorization batch: %s", e)
        raise


# ===== ENDPOINTS =====


def _validate_vectorization_request(fact_ids: List[str]) -> dict:
    """
    Validate vectorization status request parameters.

    Issue #281: Extracted helper for input validation.

    Args:
        fact_ids: List of fact IDs to check

    Returns:
        Empty dict if valid, or early return response if no facts provided

    Raises:
        ValueError: If too many fact IDs provided
    """
    if not fact_ids:
        return {
            "statuses": {},
            "summary": {
                "total_checked": 0,
                "vectorized": 0,
                "not_vectorized": 0,
                "vectorization_percentage": 0.0,
            },
            "cached": False,
            "check_time_ms": 0.0,
            "message": "No fact IDs provided",
        }

    if len(fact_ids) > 1000:
        raise ValueError(f"Too many fact IDs ({len(fact_ids)}). Maximum 1000 per request.")

    return {}


async def _get_cached_vectorization_status(kb_instance, cache_key: str, fact_count: int) -> dict:
    """
    Try to get cached vectorization status result.

    Issue #281: Extracted helper for cache retrieval.

    Args:
        kb_instance: KnowledgeBase instance
        cache_key: Redis cache key
        fact_count: Number of facts being checked (for logging)

    Returns:
        Cached result dict if found, None otherwise
    """
    try:
        cached_json = await asyncio.to_thread(kb_instance.redis_client.get, cache_key)
        if cached_json:
            cached_result = json.loads(decode_redis_value(cached_json))
            cached_result["cached"] = True
            logger.debug("Cache hit for vectorization status (%s facts)", fact_count)
            return cached_result
    except Exception as cache_err:
        logger.debug("Cache read failed (continuing without cache): %s", cache_err)

    return None


async def _cache_vectorization_result(kb_instance, cache_key: str, result: dict, fact_count: int) -> None:
    """
    Cache vectorization status result.

    Issue #281: Extracted helper for cache storage.

    Args:
        kb_instance: KnowledgeBase instance
        cache_key: Redis cache key
        result: Result to cache
        fact_count: Number of facts (for logging)
    """
    try:
        # Issue #361 - avoid blocking
        await asyncio.to_thread(
            kb_instance.redis_client.setex,
            cache_key,
            60,
            json.dumps(result),  # 60 second TTL
        )
        logger.debug("Cached vectorization status for %s facts", fact_count)
    except Exception as cache_err:
        logger.warning("Failed to cache vectorization status: %s", cache_err)


async def _perform_uncached_batch_check(
    kb_instance,
    fact_ids: List[str],
    include_dimensions: bool,
    cache_key: str,
    use_cache: bool,
) -> dict:
    """
    Perform batch check and optionally cache result.

    Args:
        kb_instance: KnowledgeBase instance
        fact_ids: List of fact IDs to check
        include_dimensions: Whether to include vector dimensions
        cache_key: Redis cache key
        use_cache: Whether to cache the result

    Returns:
        Batch check result dict. Issue #620.
    """
    logger.info("Checking vectorization status for %d facts (batch operation)", len(fact_ids))

    result = await _check_vectorization_batch_internal(kb_instance, fact_ids, include_dimensions)
    result["cached"] = False

    if use_cache:
        await _cache_vectorization_result(kb_instance, cache_key, result, len(fact_ids))

    return result


@router.post("/vectorization_status", response_model=VectorizationStatusResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="check_vectorization_status_batch",
    error_code_prefix="KNOWLEDGE_VECTORIZATION",
)
async def check_vectorization_status_batch(request: dict, req: Request, _user: dict = Depends(get_current_user)):
    """
    Check vectorization status for multiple facts in a single efficient batch operation.

    Issue #620: Uses extracted helper methods for validation, caching, and batch processing.
    """
    kb_to_use = await get_or_create_knowledge_base(req.app, force_refresh=False)

    if kb_to_use is None:
        raise InternalError("Knowledge base not initialized - please check logs for errors")

    fact_ids = request.get("fact_ids", [])
    include_dimensions = request.get("include_dimensions", False)
    use_cache = request.get("use_cache", True)

    early_return = _validate_vectorization_request(fact_ids)
    if early_return:
        return early_return

    readable = await readable_fact_ids(kb_to_use, fact_ids, _user)  # before the cache key (#16654)
    result = await _status_of(kb_to_use, readable, include_dimensions, use_cache)
    return _with_unreadable(result, fact_ids, readable)


async def _status_of(kb, fact_ids: List[str], include_dimensions: bool, use_cache: bool) -> dict:
    """The status of *fact_ids*, from the cache when it holds exactly that set in that shape."""
    if not fact_ids:
        summary = _calculate_vectorization_summary(0, 0)
        return {"statuses": {}, "summary": summary, "check_time_ms": 0.0, "cached": False}
    shape = "dimensions" if include_dimensions else "plain"
    cache_key = f"cache:vectorization_status:{shape}:{_generate_cache_key(fact_ids)}"
    if use_cache:
        cached_result = await _get_cached_vectorization_status(kb, cache_key, len(fact_ids))
        if cached_result:
            return cached_result
    return await _perform_uncached_batch_check(kb, fact_ids, include_dimensions, cache_key, use_cache)


def _with_unreadable(result: dict, asked: List[str], readable: List[str]) -> dict:
    """*result* over every id asked for; one the caller may not read reads as not vectorized, like an unknown id."""
    if len(asked) == len(readable):
        return result
    statuses = {**{fact_id: {"vectorized": False} for fact_id in asked}, **result["statuses"]}
    summary = _calculate_vectorization_summary(len(asked), result["summary"]["vectorized"])
    return {**result, "statuses": statuses, "summary": summary}


async def _fetch_batch_data(kb, batch: List[str], skip_existing: bool) -> tuple:
    """
    Fetch batch fact data and vector existence status.

    Returns:
        Tuple of (all_fact_data, fact_ids, vector_exists_map)
    """
    # Batch fetch all fact data using pipeline - eliminates N+1 queries
    async with kb.redis().pipeline() as pipe:
        for fact_key in batch:
            await pipe.hgetall(fact_key)
        all_fact_data = await pipe.execute()

    # Extract fact IDs
    fact_ids = [fact_key.split(":", 1)[-1] for fact_key in batch]

    # If skip_existing, also batch check vector existence
    vector_exists = {}
    if skip_existing:
        async with kb.redis().pipeline() as pipe:
            for fact_id in fact_ids:
                await pipe.exists(f"llama_index/vector_{fact_id}")
            exists_results = await pipe.execute()
            vector_exists = dict(zip(fact_ids, exists_results))

    return all_fact_data, fact_ids, vector_exists


async def _process_single_fact(
    kb,
    fact_key: str,
    fact_data: dict,
    fact_id: str,
    skip_existing: bool,
    vector_exists: dict,
) -> tuple:
    """
    Process a single fact for vectorization.

    Returns:
        Tuple of (success: bool, skipped: bool, result_entry: dict or None)
    """
    if not fact_data:
        logger.warning("No data found for fact key: %s", fact_key)
        return False, False, None

    # Check if already vectorized
    if skip_existing and vector_exists.get(fact_id):
        return False, True, None

    # Issue #552: vectorize_existing_fact() only takes fact_id
    # The method retrieves content/metadata internally via _get_fact_for_vectorization
    result = await kb.vectorize_existing_fact(fact_id=fact_id)

    if result.get("status") == "success" and result.get("vector_indexed"):
        return True, False, {"fact_id": fact_id, "status": "vectorized"}

    logger.warning("Failed to vectorize fact %s: %s", fact_id, result.get("message"))
    return False, False, None


async def _process_single_fact_safe(
    kb,
    fact_key: str,
    fact_data: dict,
    fact_id: str,
    skip_existing: bool,
    vector_exists: dict,
) -> tuple:
    """Process a single fact with exception handling. (Issue #315 - extracted)"""
    try:
        return await _process_single_fact(kb, fact_key, fact_data, fact_id, skip_existing, vector_exists)
    except Exception as e:
        logger.error("Error processing fact %s: %s", fact_key, e)
        return False, False, None


async def _process_batch(kb, batch: list, batch_num: int, total_batches: int, skip_existing: bool) -> tuple:
    """
    Process a single batch of facts for vectorization (Issue #486: extracted).

    Returns:
        Tuple of (success_count, failed_count, skipped_count, processed_facts)
    """
    success_count = 0
    failed_count = 0
    skipped_count = 0
    processed_facts = []

    logger.info("Processing batch %d/%d (%d facts)", batch_num + 1, total_batches, len(batch))

    try:
        all_fact_data, fact_ids, vector_exists = await _fetch_batch_data(kb, batch, skip_existing)
    except RedisError as e:
        logger.error("Redis error in batch %d: %s", batch_num + 1, e)
        return 0, len(batch), 0, []

    for fact_key, fact_data, fact_id in zip(batch, all_fact_data, fact_ids):
        success, skipped, result_entry = await _process_single_fact_safe(
            kb, fact_key, fact_data, fact_id, skip_existing, vector_exists
        )
        if success:
            success_count += 1
            if result_entry:
                processed_facts.append(result_entry)
        elif skipped:
            skipped_count += 1
        else:
            failed_count += 1

    return success_count, failed_count, skipped_count, processed_facts


async def _process_all_batches(kb, fact_keys: list, batch_size: int, batch_delay: float, skip_existing: bool) -> tuple:
    """
    Process all batches of facts for vectorization (Issue #486: extracted).

    Returns:
        Tuple of (total_success, total_failed, total_skipped, all_processed_facts, total_batches)
    """
    total_success = 0
    total_failed = 0
    total_skipped = 0
    all_processed_facts = []

    total_batches = (len(fact_keys) + batch_size - 1) // batch_size

    for batch_num in range(total_batches):
        start_idx = batch_num * batch_size
        end_idx = min(start_idx + batch_size, len(fact_keys))
        batch = fact_keys[start_idx:end_idx]

        success, failed, skipped, processed = await _process_batch(kb, batch, batch_num, total_batches, skip_existing)
        total_success += success
        total_failed += failed
        total_skipped += skipped
        all_processed_facts.extend(processed)

        if batch_num < total_batches - 1:
            await asyncio.sleep(batch_delay)

    return (
        total_success,
        total_failed,
        total_skipped,
        all_processed_facts,
        total_batches,
    )


def _build_empty_vectorization_response() -> dict:
    """
    Build response for when no facts are found to vectorize.

    Returns:
        Empty vectorization response dict. Issue #620.
    """
    return {
        "status": "success",
        "message": "No facts found to vectorize",
        "processed": 0,
        "success": 0,
        "failed": 0,
        "skipped": 0,
    }


def _build_vectorization_response(
    fact_count: int,
    success: int,
    failed: int,
    skipped: int,
    total_batches: int,
    processed_facts: list,
) -> dict:
    """
    Build response for completed vectorization.

    Args:
        fact_count: Total facts processed
        success: Successful vectorizations
        failed: Failed vectorizations
        skipped: Skipped facts (already vectorized)
        total_batches: Number of batches processed
        processed_facts: List of processed fact details

    Returns:
        Vectorization response dict. Issue #620.
    """
    return {
        "status": "success",
        "message": (f"Vectorization complete: {success} successful, " f"{failed} failed, {skipped} skipped"),
        "processed": fact_count,
        "success": success,
        "failed": failed,
        "skipped": skipped,
        "batches": total_batches,
        "details": processed_facts[:10],
    }


@router.post("/vectorize_facts", response_model=VectorizeFactsResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="vectorize_existing_facts",
    error_code_prefix="KNOWLEDGE_VECTORIZATION",
)
async def vectorize_existing_facts(
    req: Request,
    batch_size: int = 50,
    batch_delay: float = 0.5,
    skip_existing: bool = True,
    _admin: bool = Depends(check_admin_permission),
):
    """
    Generate vector embeddings for facts in Redis.

    Issue #620: Refactored to use extracted helper methods.

    Args:
        batch_size: Number of facts to process per batch (default: 50)
        batch_delay: Delay in seconds between batches (default: 0.5)
        skip_existing: Skip facts that already have vectors (default: True)
    """
    kb = await get_or_create_knowledge_base(req.app)

    if not kb:
        raise HTTPException(status_code=500, detail="Knowledge base not initialized")

    fact_keys = await kb._scan_redis_keys_async("fact:*")

    if not fact_keys:
        return _build_empty_vectorization_response()

    logger.info(
        "Starting batched vectorization of %d facts (batch_size=%d, delay=%ss)",
        len(fact_keys),
        batch_size,
        batch_delay,
    )

    (
        success,
        failed,
        skipped,
        processed_facts,
        total_batches,
    ) = await _process_all_batches(kb, fact_keys, batch_size, batch_delay, skip_existing)

    logger.info("Batched vectorization complete - index updated automatically")

    return _build_vectorization_response(len(fact_keys), success, failed, skipped, total_batches, processed_facts)


# ===== INDIVIDUAL DOCUMENT VECTORIZATION =====


async def _update_job_status(kb_instance, job_id: str, job_data: Metadata) -> None:
    """
    Update job status in Redis with 1-hour TTL.

    Issue #281: Extracted helper for job status updates.

    Args:
        kb_instance: KnowledgeBase instance with redis_client
        job_id: Job tracking ID
        job_data: Job data dictionary to store
    """
    # Issue #361 - avoid blocking
    await asyncio.to_thread(
        kb_instance.redis_client.setex,
        f"vectorization_job:{job_id}",
        3600,  # 1 hour TTL
        json.dumps(job_data),
    )


async def _get_fact_content(kb_instance, fact_id: str) -> tuple:
    """
    Retrieve fact content and metadata from Redis.

    Issue #281: Extracted helper for fact retrieval.

    Args:
        kb_instance: KnowledgeBase instance
        fact_id: ID of fact to retrieve

    Returns:
        Tuple of (content, metadata)

    Raises:
        ValueError: If fact not found
    """
    fact_key = f"fact:{fact_id}"
    # Issue #361 - avoid blocking
    fact_hash = await asyncio.to_thread(kb_instance.redis_client.hgetall, fact_key)

    if not fact_hash:
        raise ValueError(f"Fact {fact_id} not found in knowledge base")

    # Extract content
    content = (
        fact_hash.get("content", "")
        if isinstance(fact_hash.get("content"), str)
        else fact_hash.get("content", b"").decode("utf-8")
    )

    metadata_str = fact_hash.get("metadata", "{}")
    metadata = parse_fact_metadata(fact_id, metadata_str, strict=True)  # #18220
    if metadata is None:
        raise ValueError(f"Fact {fact_id} has non-object metadata")

    return content, metadata


async def _check_already_vectorized(kb_instance, fact_id: str) -> bool:
    """
    Check if fact is already vectorized.

    Issue #281: Extracted helper for vectorization check.

    Args:
        kb_instance: KnowledgeBase instance
        fact_id: ID of fact to check

    Returns:
        True if already vectorized, False otherwise
    """
    vector_key = f"llama_index/vector_{fact_id}"
    # Issue #361 - avoid blocking
    return await asyncio.to_thread(kb_instance.redis_client.exists, vector_key)


def _create_initial_job_data(job_id: str, fact_id: str) -> Metadata:
    """
    Create initial job data structure.

    Issue #281: Extracted helper for job initialization.

    Args:
        job_id: Job tracking ID
        fact_id: Fact ID being processed

    Returns:
        Initial job data dictionary
    """
    return {
        "job_id": job_id,
        "fact_id": fact_id,
        "status": "processing",
        "progress": 10,
        "started_at": datetime.now(tz=timezone.utc).isoformat(),
        "completed_at": None,
        "error": None,
        "result": None,
    }


async def _fetch_existing_job(kb_instance, job_id: str) -> tuple:
    """
    Fetch existing job data from Redis.

    Args:
        kb_instance: KnowledgeBase instance
        job_id: Job ID to fetch

    Returns:
        Tuple of (job_data dict, fact_id). Issue #620.

    Raises:
        HTTPException: If job not found or missing fact_id
    """
    job_json = await asyncio.to_thread(kb_instance.redis_client.get, f"vectorization_job:{job_id}")

    if not job_json:
        raise HTTPException(status_code=404, detail=f"Job {job_id} not found")

    job_data = json.loads(job_json)
    fact_id = job_data.get("fact_id")

    if not fact_id:
        raise HTTPException(status_code=400, detail="Job does not contain fact_id")

    return job_data, fact_id


def _create_retry_job_data(new_job_id: str, fact_id: str, original_job_id: str) -> Metadata:
    """
    Create job data structure for a retry job.

    Args:
        new_job_id: New job tracking ID
        fact_id: Fact ID to vectorize
        original_job_id: ID of the original failed job

    Returns:
        Retry job data dictionary. Issue #620.
    """
    return {
        "job_id": new_job_id,
        "fact_id": fact_id,
        "status": "pending",
        "progress": 0,
        "started_at": datetime.now(tz=timezone.utc).isoformat(),
        "completed_at": None,
        "error": None,
        "result": None,
        "retry_of": original_job_id,
    }


async def _store_and_start_retry_job(
    kb_instance,
    new_job_id: str,
    job_data: dict,
    fact_id: str,
    background_tasks: BackgroundTasks,
    force: bool,
) -> None:
    """
    Store retry job in Redis and start background vectorization.

    Args:
        kb_instance: KnowledgeBase instance
        new_job_id: New job ID
        job_data: Job data to store
        fact_id: Fact ID to vectorize
        background_tasks: FastAPI background tasks
        force: Force re-vectorization flag. Issue #620.
    """
    await asyncio.to_thread(
        kb_instance.redis_client.setex,
        f"vectorization_job:{new_job_id}",
        3600,
        json.dumps(job_data),
    )

    background_tasks.add_task(_vectorize_fact_background, kb_instance, fact_id, new_job_id, force)


async def _validate_fact_exists(kb_instance, fact_id: str) -> None:
    """
    Validate that a fact exists in Redis.

    Args:
        kb_instance: KnowledgeBase instance
        fact_id: Fact ID to validate

    Raises:
        HTTPException: If fact not found. Issue #620.
    """
    fact_key = f"fact:{fact_id}"
    fact_data = await asyncio.to_thread(kb_instance.redis_client.hgetall, fact_key)
    if not fact_data:
        raise HTTPException(status_code=404, detail=f"Fact {fact_id} not found in knowledge base")


def _create_pending_job_data(job_id: str, fact_id: str) -> Metadata:
    """
    Create pending job data structure for individual vectorization.

    Args:
        job_id: Job tracking ID
        fact_id: Fact ID to vectorize

    Returns:
        Pending job data dictionary. Issue #620.
    """
    return {
        "job_id": job_id,
        "fact_id": fact_id,
        "status": "pending",
        "progress": 0,
        "started_at": datetime.now(tz=timezone.utc).isoformat(),
        "completed_at": None,
        "error": None,
        "result": None,
    }


async def _store_and_start_job(
    kb_instance,
    job_id: str,
    job_data: dict,
    fact_id: str,
    background_tasks: BackgroundTasks,
    force: bool,
) -> None:
    """
    Store job in Redis and start background vectorization.

    Args:
        kb_instance: KnowledgeBase instance
        job_id: Job ID
        job_data: Job data to store
        fact_id: Fact ID to vectorize
        background_tasks: FastAPI background tasks
        force: Force re-vectorization flag. Issue #620.
    """
    await asyncio.to_thread(
        kb_instance.redis_client.setex,
        f"vectorization_job:{job_id}",
        3600,
        json.dumps(job_data),
    )

    background_tasks.add_task(_vectorize_fact_background, kb_instance, fact_id, job_id, force)


async def _handle_already_vectorized(kb_instance, job_id: str, job_data: dict, fact_id: str) -> None:
    """
    Handle case where fact is already vectorized.

    Issue #665: Extracted helper for already-vectorized case.

    Args:
        kb_instance: KnowledgeBase instance
        job_id: Job tracking ID
        job_data: Job data to update
        fact_id: Fact ID
    """
    logger.info(f"Fact {fact_id} already vectorized, skipping (use force=true to re-vectorize)")
    job_data.update(
        {
            "status": "completed",
            "progress": 100,
            "completed_at": datetime.now(tz=timezone.utc).isoformat(),
            "result": {
                "status": "skipped",
                "message": "Fact already vectorized",
                "fact_id": fact_id,
                "vector_indexed": True,
            },
        }
    )
    await _update_job_status(kb_instance, job_id, job_data)


async def _perform_vectorization(kb_instance, fact_id: str, job_id: str, job_data: dict) -> None:
    """
    Perform the actual vectorization and update job status.

    Issue #665: Extracted helper for vectorization execution.

    Args:
        kb_instance: KnowledgeBase instance
        fact_id: Fact ID to vectorize
        job_id: Job tracking ID
        job_data: Job data to update
    """
    # Debug: Log KB state before vectorization
    logger.debug(
        f"KB state before vectorization: initialized={getattr(kb_instance, 'initialized', 'N/A')}, "
        f"vector_store={kb_instance.vector_store is not None}, "
        f"llama_index_configured={getattr(kb_instance, 'llama_index_configured', 'N/A')}"
    )

    # Issue #552: vectorize_existing_fact() only takes fact_id
    # The method retrieves content/metadata internally via _get_fact_for_vectorization
    result = await kb_instance.vectorize_existing_fact(fact_id=fact_id)

    # Update job with result
    job_data["progress"] = 90
    job_data["result"] = result

    if result.get("status") == "success" and result.get("vector_indexed"):
        job_data["status"] = "completed"
        job_data["progress"] = 100
        logger.info("Successfully vectorized fact %s in job %s", fact_id, job_id)
    else:
        job_data["status"] = "failed"
        job_data["error"] = result.get("message", "Unknown error")
        logger.error(f"Failed to vectorize fact {fact_id} in job {job_id}: {job_data['error']}")

    job_data["completed_at"] = datetime.now(tz=timezone.utc).isoformat()
    await _update_job_status(kb_instance, job_id, job_data)


async def _vectorize_fact_background(kb_instance, fact_id: str, job_id: str, force: bool = False):
    """
    Background task to vectorize a single fact and track progress in Redis.

    Issue #665: Refactored from 95 lines to use additional extracted helpers.

    Args:
        kb_instance: KnowledgeBase instance
        fact_id: ID of fact to vectorize
        job_id: Job tracking ID
        force: Force re-vectorization even if already vectorized
    """
    job_data = _create_initial_job_data(job_id, fact_id)

    try:
        # Initialize job status
        await _update_job_status(kb_instance, job_id, job_data)
        logger.info("Started vectorization job %s for fact %s", job_id, fact_id)

        # Get fact content (Issue #281: uses helper)
        content, metadata = await _get_fact_content(kb_instance, fact_id)

        # Update progress to 30%
        job_data["progress"] = 30
        await _update_job_status(kb_instance, job_id, job_data)

        # Check if already vectorized (Issue #665: uses helper)
        if not force and await _check_already_vectorized(kb_instance, fact_id):
            await _handle_already_vectorized(kb_instance, job_id, job_data, fact_id)
            return

        # Update progress to 50%
        job_data["progress"] = 50
        await _update_job_status(kb_instance, job_id, job_data)

        # Perform vectorization (Issue #665: uses helper)
        await _perform_vectorization(kb_instance, fact_id, job_id, job_data)

    except Exception:
        error_msg = "Vectorization did not succeed"
        logger.error(f"Error in vectorization job {job_id} for fact {fact_id}: {error_msg}")

        # Update job with error
        job_data.update(
            {
                "status": "failed",
                "progress": 0,
                "completed_at": datetime.now(tz=timezone.utc).isoformat(),
                "error": error_msg,
                "result": None,
            }
        )
        await _update_job_status(kb_instance, job_id, job_data)


@router.post("/vectorize_fact/{fact_id}", response_model=VectorizeFactJobResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="vectorize_individual_fact",
    error_code_prefix="KNOWLEDGE_VECTORIZATION",
)
async def vectorize_individual_fact(
    fact_id: str,
    req: Request,
    background_tasks: BackgroundTasks,
    force: bool = False,
    _admin: bool = Depends(check_admin_permission),
):
    """
    Vectorize a single fact by ID with progress tracking.

    Issue #620: Refactored to use extracted helper methods.

    Args:
        fact_id: ID of the fact to vectorize
        force: Force re-vectorization even if already vectorized (default: False)

    Returns:
        Job tracking information with job_id for status monitoring
    """
    kb = await get_or_create_knowledge_base(req.app, force_refresh=False)

    if kb is None:
        raise HTTPException(status_code=500, detail="Knowledge base not initialized")

    # Validate fact exists (Issue #620: uses helper)
    await _validate_fact_exists(kb, fact_id)

    # Create and store job (Issue #620: uses helpers)
    job_id = str(uuid.uuid4())
    job_data = _create_pending_job_data(job_id, fact_id)

    await _store_and_start_job(kb, job_id, job_data, fact_id, background_tasks, force)

    logger.info("Created vectorization job %s for fact %s (force=%s)", job_id, fact_id, force)

    return {
        "status": "success",
        "message": "Vectorization job started",
        "job_id": job_id,
        "fact_id": fact_id,
        "force": force,
    }


# ===== BATCH DOCUMENT VECTORIZATION (Issue #2077) =====


async def _vectorize_single_document(kb, document_id: str) -> dict:
    """
    Vectorize a single document by ID, returning a per-document result dict.

    Reuses kb.vectorize_existing_fact() to avoid duplicating vectorization logic.
    Returns result dict with id, status, and optional error. Issue #2077.
    """
    try:
        result = await kb.vectorize_existing_fact(fact_id=document_id)
        if result.get("status") == "success" and result.get("vector_indexed"):
            return {"id": document_id, "status": "success"}
        error_msg = result.get("message", "Vectorization did not produce a vector")
        logger.warning("Vectorization failed for %s: %s", document_id, error_msg)
        return {"id": document_id, "status": "error", "error": error_msg}
    except Exception as e:
        logger.error("Vectorization error for %s: %s", document_id, e)
        return {"id": document_id, "status": "error", "error": "Vectorization failed"}


@router.post("/vectorize_documents", response_model=VectorizeDocumentsResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="batch_vectorize_documents",
    error_code_prefix="KNOWLEDGE_VECTORIZATION",
)
async def batch_vectorize_documents(
    request: BatchVectorizeRequest,
    req: Request,
    _admin: bool = Depends(check_admin_permission),
):
    """
    Vectorize multiple documents in a single request.

    Eliminates the N+1 HTTP round-trips the frontend would otherwise make by
    accepting a list of document IDs and processing them server-side.

    Issue #2077: replaces Promise.allSettled N+1 workaround in
    useKnowledgeVectorization.ts.

    Args:
        request: BatchVectorizeRequest with list of document IDs

    Returns:
        Per-document results with aggregate succeeded/total counts
    """
    kb = await get_or_create_knowledge_base(req.app, force_refresh=False)

    if kb is None:
        raise HTTPException(status_code=500, detail="Knowledge base not initialized")

    logger.info("Starting batch vectorization for %d documents", len(request.document_ids))

    semaphore = asyncio.Semaphore(10)

    async def _bounded_vectorize(doc_id: str) -> dict:
        async with semaphore:
            return await _vectorize_single_document(kb, doc_id)

    results = await asyncio.gather(*[_bounded_vectorize(doc_id) for doc_id in request.document_ids])

    succeeded = sum(1 for r in results if r["status"] == "success")
    logger.info(
        "Batch vectorization complete: %d/%d succeeded",
        succeeded,
        len(request.document_ids),
    )

    return {
        "results": results,
        "total": len(request.document_ids),
        "succeeded": succeeded,
    }


@router.get("/vectorize_job/{job_id}", response_model=VectorizeJobStatusResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_vectorization_job_status",
    error_code_prefix="KNOWLEDGE_VECTORIZATION",
)
async def get_vectorization_job_status(job_id: str, req: Request, _user: dict = Depends(get_current_user)):
    """
    Get the status of a vectorization job.

    Args:
        job_id: Job tracking ID

    Returns:
        Job status information including progress and result
    """
    kb = await get_or_create_knowledge_base(req.app, force_refresh=False)

    if kb is None:
        raise HTTPException(status_code=500, detail="Knowledge base not initialized")

    # Get job data from Redis
    # Issue #361 - avoid blocking
    job_json = await asyncio.to_thread(kb.redis_client.get, f"vectorization_job:{job_id}")

    if not job_json:
        raise HTTPException(status_code=404, detail=f"Vectorization job {job_id} not found")

    job_data = json.loads(job_json)
    if not await readable_fact_ids(kb, [job_data.get("fact_id") or ""], _user):
        raise HTTPException(status_code=404, detail=f"Vectorization job {job_id} not found")

    return {"status": "success", "job": job_data}


def _filter_failed_jobs(results: list) -> List[dict]:
    """Filter and parse failed jobs from Redis results."""
    failed_jobs = []
    for job_json in results:
        if not job_json:
            continue
        job_data = json.loads(job_json)
        if job_data.get("status") == "failed":
            failed_jobs.append(job_data)
    return failed_jobs


def _collect_failed_keys(keys: list, results: list) -> List[str]:
    """Collect keys of failed jobs from Redis results."""
    failed_keys = []
    for key, job_json in zip(keys, results):
        if not job_json:
            continue
        job_data = json.loads(job_json)
        if job_data.get("status") == "failed":
            failed_keys.append(key)
    return failed_keys


@router.get("/vectorize_jobs/failed", response_model=FailedJobsResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_failed_vectorization_jobs",
    error_code_prefix="KNOWLEDGE_VECTORIZATION",
)
async def get_failed_vectorization_jobs(req: Request, _user: dict = Depends(get_current_user)):
    """
    Get all failed vectorization jobs from Redis.

    Returns:
        List of failed jobs with their error details
    """
    kb = await get_or_create_knowledge_base(req.app, force_refresh=False)

    if kb is None:
        raise HTTPException(status_code=500, detail="Knowledge base not initialized")

    # Use SCAN to iterate through keys efficiently
    # Issue #361 - avoid blocking - wrap all Redis ops in helper
    def _scan_failed_jobs():
        failed_jobs = []
        cursor = 0
        while True:
            cursor, keys = kb.redis_client.scan(cursor, match="vectorization_job:*", count=100)

            if not keys:
                if cursor == 0:
                    break
                continue

            # Use pipeline for batch operations
            pipe = kb.redis_client.pipeline()
            for key in keys:
                pipe.get(key)
            results = pipe.execute()

            # Filter failed jobs (extracted helper reduces nesting)
            failed_jobs.extend(_filter_failed_jobs(results))

            if cursor == 0:
                break
        return failed_jobs

    failed_jobs = await asyncio.to_thread(_scan_failed_jobs)
    owners = [str(job.get("fact_id") or "") for job in failed_jobs]
    allowed = set(await readable_fact_ids(kb, owners, _user))
    failed_jobs = [job for job, fact_id in zip(failed_jobs, owners) if fact_id in allowed]

    return {
        "status": "success",
        "failed_jobs": failed_jobs,
        "total_failed": len(failed_jobs),
    }


@router.post("/vectorize_jobs/{job_id}/retry", response_model=RetryJobResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="retry_vectorization_job",
    error_code_prefix="KNOWLEDGE_VECTORIZATION",
)
async def retry_vectorization_job(
    job_id: str,
    req: Request,
    background_tasks: BackgroundTasks,
    force: bool = False,
    _admin: bool = Depends(check_admin_permission),
):
    """
    Retry a failed vectorization job.

    Issue #620: Refactored to use extracted helper methods.

    Args:
        job_id: ID of the failed job to retry
        force: Force re-vectorization even if already vectorized

    Returns:
        New job tracking information
    """
    kb = await get_or_create_knowledge_base(req.app, force_refresh=False)

    if kb is None:
        raise HTTPException(status_code=500, detail="Knowledge base not initialized")

    # Fetch original job data (Issue #620: uses helper)
    _, fact_id = await _fetch_existing_job(kb, job_id)

    # Create and store retry job (Issue #620: uses helpers)
    new_job_id = str(uuid.uuid4())
    job_data = _create_retry_job_data(new_job_id, fact_id, job_id)

    await _store_and_start_retry_job(kb, new_job_id, job_data, fact_id, background_tasks, force)

    logger.info("Retrying vectorization job %s as %s", job_id, new_job_id)

    return {
        "status": "success",
        "message": "Retry job started",
        "new_job_id": new_job_id,
        "fact_id": fact_id,
        "original_job_id": job_id,
    }


@router.delete("/vectorize_jobs/{job_id}", response_model=DeleteJobResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="delete_vectorization_job",
    error_code_prefix="KNOWLEDGE_VECTORIZATION",
)
async def delete_vectorization_job(job_id: str, req: Request, _admin: bool = Depends(check_admin_permission)):
    """
    Delete a vectorization job record from Redis.

    Args:
        job_id: ID of the job to delete

    Returns:
        Deletion confirmation
    """
    kb = await get_or_create_knowledge_base(req.app, force_refresh=False)

    if kb is None:
        raise HTTPException(status_code=500, detail="Knowledge base not initialized")

    # Delete job from Redis
    # Issue #361 - avoid blocking
    deleted = await asyncio.to_thread(kb.redis_client.delete, f"vectorization_job:{job_id}")

    if deleted == 0:
        raise HTTPException(status_code=404, detail=f"Job {job_id} not found")

    logger.info("Deleted vectorization job %s", job_id)

    return {
        "status": "success",
        "message": f"Job {job_id} deleted",
        "job_id": job_id,
    }


@router.delete("/vectorize_jobs/failed/clear", response_model=ClearFailedJobsResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="clear_failed_vectorization_jobs",
    error_code_prefix="KNOWLEDGE_VECTORIZATION",
)
async def clear_failed_vectorization_jobs(req: Request, _admin: bool = Depends(check_admin_permission)):
    """
    Clear all failed vectorization jobs from Redis.

    Returns:
        Number of jobs cleared
    """
    kb = await get_or_create_knowledge_base(req.app, force_refresh=False)

    if kb is None:
        raise HTTPException(status_code=500, detail="Knowledge base not initialized")

    # Issue #361 - avoid blocking - wrap all Redis ops in helper
    def _clear_failed_jobs():
        deleted_count = 0
        cursor = 0
        while True:
            cursor, keys = kb.redis_client.scan(cursor, match="vectorization_job:*", count=100)

            if not keys:
                if cursor == 0:
                    break
                continue

            # Use pipeline for batch operations
            pipe = kb.redis_client.pipeline()
            for key in keys:
                pipe.get(key)
            results = pipe.execute()

            # Collect failed job keys (using extracted helper)
            failed_keys = _collect_failed_keys(keys, results)

            # Delete failed jobs in batch
            if failed_keys:
                kb.redis_client.delete(*failed_keys)
                deleted_count += len(failed_keys)

            if cursor == 0:
                break
        return deleted_count

    deleted_count = await asyncio.to_thread(_clear_failed_jobs)

    logger.info("Cleared %s failed vectorization jobs", deleted_count)

    return {
        "status": "success",
        "message": f"Cleared {deleted_count} failed jobs",
        "deleted_count": deleted_count,
    }


@router.post("/vectorize_facts/background", response_model=BackgroundVectorizationResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="start_background_vectorization",
    error_code_prefix="KNOWLEDGE_VECTORIZATION",
)
async def start_background_vectorization(
    req: Request,
    background_tasks: BackgroundTasks,
    _admin: bool = Depends(check_admin_permission),
):
    """
    Start background vectorization of all pending facts.
    Returns immediately while vectorization runs in the background.
    """
    kb = await get_or_create_knowledge_base(req.app)
    if not kb:
        raise HTTPException(status_code=500, detail="Knowledge base not initialized")

    vectorizer = get_background_vectorizer()

    # Add vectorization to background tasks
    background_tasks.add_task(vectorizer.vectorize_pending_facts, kb)

    return {
        "status": "started",
        "message": "Background vectorization started",
        "last_run": vectorizer.last_run.isoformat() if vectorizer.last_run else None,
        "is_running": vectorizer.is_running,
    }


@router.get("/vectorize_facts/status", response_model=VectorizationStatusPollResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_vectorization_status",
    error_code_prefix="KNOWLEDGE_VECTORIZATION",
)
async def get_vectorization_status(req: Request, _user: dict = Depends(get_current_user)):
    """Get the status of background vectorization"""
    vectorizer = get_background_vectorizer()

    return {
        "is_running": vectorizer.is_running,
        "last_run": vectorizer.last_run.isoformat() if vectorizer.last_run else None,
        "check_interval": vectorizer.check_interval,
        "batch_size": vectorizer.batch_size,
    }


# ===== CONTEXTUAL RETRIEVAL REINDEX (Issue #1513) =====

_REINDEX_DEFAULT_COLLECTION = "knowledge_vectors"

# Reindex task state (#1513, #1761)
_reindex_state: dict = {
    "is_running": False,
    "enriched_count": 0,
    "total_count": 0,
    "started_at": None,
    "completed_at": None,
    "error": None,
}


async def _fetch_unenriched_ids(collection, batch_size: int) -> list:
    """Fetch IDs of chunks without context using where filter.

    Returns list of all unenriched chunk IDs. (#1513)
    """
    where = without_quarantine({"has_context": {"$ne": True}})  # #19163
    found = await gather_pages(collection.get, page_size=batch_size, where=where, include=[])  # ids only
    return found["ids"]


async def _fetch_chunks_by_ids(collection, chunk_ids: list) -> list:
    """Fetch full chunk data for a list of IDs.

    Returns list of (id, document, metadata) tuples. (#1513)
    """
    results = await collection.get(
        ids=chunk_ids,
        where=without_quarantine(),  # #19163: the enricher sends chunk text to an LLM
        include=["documents", "metadatas"],
    )
    ids = results.get("ids", [])
    documents = results.get("documents", [])
    metadatas = results.get("metadatas", [])

    return [
        (cid, documents[i] if i < len(documents) else "", metadatas[i] if i < len(metadatas) else {})
        for i, cid in enumerate(ids)
    ]


async def _enrich_document_group(
    collection,
    cognifier: ContextGeneratorCognifier,
    doc_id: str,
    chunks: list,
) -> int:
    """Enrich chunks for a single document and upsert back.

    Returns number of chunks enriched. (#1513)
    """
    context = _build_pipeline_context(doc_id, chunks)
    context = await cognifier.process(context)
    return await _upsert_enriched_chunks(collection, chunks, context)


def _build_pipeline_context(doc_id: str, chunks: list) -> PipelineContext:
    """Build PipelineContext from raw chunk tuples (#1513)."""
    context = PipelineContext()
    try:
        context.document_id = UUID(doc_id)
    except (ValueError, TypeError):
        context.document_id = None

    for idx, (_, doc_text, meta) in enumerate(chunks):
        processed = ProcessedChunk(
            content=doc_text or "",
            document_id=context.document_id or UUID(int=0),
            chunk_index=meta.get("chunk_index", idx),
            metadata=dict(meta),
            document_type=meta.get("document_type", "unknown"),
        )
        context.chunks.append(processed)
    return context


def _unwrap_collection(collection):
    """The raw ChromaDB collection behind an async collection wrapper."""
    return getattr(collection, "_collection", collection)


def _collection_embedding_function(collection):
    """The embedding function that matches the collection's stored vectors.

    Prefers the raw ChromaDB collection's embedding function; falls back to
    the collection's own ``embedding_function`` attribute (wrappers and test
    fakes expose it that way). Raises ``RuntimeError`` naming the
    collection when no embedding function can be determined, so a
    documents-only upsert never silently embeds with the wrong model.
    """
    raw = _unwrap_collection(collection)
    for candidate in (
        getattr(raw, "_embedding_function", None),
        getattr(raw, "embedding_function", None),
        getattr(collection, "embedding_function", None),
    ):
        if callable(candidate):
            return candidate
    name = getattr(collection, "name", None) or "<unknown>"
    raise RuntimeError(
        f"Cannot determine the embedding function for collection '{name}': "
        "no embedding function is set on the collection"
    )


def _embed_texts_with_collection_model(collection, texts: list) -> list:
    """Embed each text with the collection's own embedding function.

    The embedding function is called with the list of input texts and must
    return one embedding vector per text (the ChromaDB embedding-function
    protocol).
    """
    embedding_function = _collection_embedding_function(collection)
    return list(embedding_function(texts))


def _note_reindex_failure(message: str) -> None:
    """Record a reindex failure in the task state (first failure wins)."""
    if _reindex_state.get("error") is None:
        _reindex_state["error"] = message


async def _upsert_enriched_chunks(collection, original_chunks: list, context: PipelineContext) -> int:
    """Upsert enriched chunks back to ChromaDB (#1513)."""
    update_ids = []
    update_docs = []
    update_metas = []
    for i, (chunk_id, _, original_meta) in enumerate(original_chunks):
        if i < len(context.chunks):
            enriched = context.chunks[i]
            updated_meta = {**original_meta, **enriched.metadata}
            update_ids.append(chunk_id)
            update_docs.append(enriched.content)
            update_metas.append(updated_meta)

    if update_ids:
        # #23802 CodeRabbit: the enriched text must be embedded with the
        # collection's own model, not the collection's default one.
        embeddings = _embed_texts_with_collection_model(collection, update_docs)
        await collection.upsert(
            ids=update_ids,
            embeddings=embeddings,
            documents=update_docs,
            metadatas=update_metas,
        )
    return len(update_ids)


async def _process_id_batch(collection, cognifier, chunk_ids: list) -> int:
    """Process a batch of chunk IDs: fetch, group, enrich (#1513)."""
    chunks = await _fetch_chunks_by_ids(collection, chunk_ids)
    doc_groups = defaultdict(list)
    for chunk_id, doc_text, meta in chunks:
        did = meta.get("document_id", "unknown")
        doc_groups[did].append((chunk_id, doc_text, meta))

    enriched = 0
    for did, group in doc_groups.items():
        try:
            enriched += await _enrich_document_group(collection, cognifier, did, group)
        except Exception as exc:
            logger.exception("Failed to enrich doc '%s'", did)
            _note_reindex_failure(
                "Collection '%s' doc '%s' could not be enriched: %s" % (getattr(collection, "name", "?"), did, exc)
            )
    return enriched


async def _reindex_with_context_task(
    collection_name: str,
    batch_size: int,
) -> None:
    """Background task wrapper with state tracking (#1513, #1761)."""
    _reindex_state["is_running"] = True
    _reindex_state["enriched_count"] = 0
    _reindex_state["total_count"] = 0
    _reindex_state["started_at"] = utc_timestamp()
    _reindex_state["completed_at"] = None
    _reindex_state["error"] = None
    try:
        await _run_reindex(collection_name, batch_size)
    except Exception as exc:
        _reindex_state["error"] = str(exc)
        logger.exception("Reindex task failed")
    finally:
        _reindex_state["is_running"] = False
        _reindex_state["completed_at"] = utc_timestamp()


async def _open_reindex_collection(collection_name: str):
    """Open an existing collection in the store it lives in; never create one (#23802)."""
    try:
        client = await explorer_view(await get_async_chromadb_client())
        return await client.get_collection(collection_name)
    except Exception as exc:
        logger.exception("Failed to open collection '%s'", collection_name)
        raise RuntimeError(f"Collection '{collection_name}' could not be opened: {exc}") from exc


async def _run_reindex(collection_name: str, batch_size: int) -> None:
    """Core reindex logic, separated for testability (#1513)."""
    collection = await _open_reindex_collection(collection_name)
    cognifier = ContextGeneratorCognifier()

    try:
        all_ids = await _fetch_unenriched_ids(collection, batch_size)
    except Exception as exc:
        logger.exception("Failed to fetch unenriched chunk IDs")
        raise RuntimeError(f"Collection '{collection_name}' ids could not be read: {exc}") from exc

    if not all_ids:
        logger.info("No unenriched chunks in '%s'", collection_name)
        return

    _reindex_state["total_count"] = len(all_ids)
    enriched_total = 0
    for i in range(0, len(all_ids), batch_size):
        batch_ids = all_ids[i : i + batch_size]
        try:
            count = await _process_id_batch(collection, cognifier, batch_ids)
            enriched_total += count
            _reindex_state["enriched_count"] = enriched_total
        except Exception as exc:
            logger.exception("Failed batch at index %d", i)
            _note_reindex_failure(
                "Collection '%s' batch at index %d could not be processed: %s" % (collection_name, i, exc)
            )

    logger.info(
        "Reindex complete: enriched %d/%d chunks in '%s'",
        enriched_total,
        len(all_ids),
        collection_name,
    )


@router.post(
    "/reindex_with_context",
    response_model=ReindexWithContextResponse,
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="reindex_with_context",
    error_code_prefix="KNOWLEDGE_VECTORIZATION",
)
async def reindex_with_context(
    request: ReindexWithContextRequest,
    background_tasks: BackgroundTasks,
    _admin: bool = Depends(check_admin_permission),
) -> ReindexWithContextResponse:
    """Retroactively enrich chunks with contextual retrieval.

    Runs as a background task. Only processes chunks without
    has_context metadata. Guarded by CONTEXT_ENABLED env var.
    Issue #1513.
    """
    if not ContextGeneratorCognifier.is_enabled():
        raise HTTPException(
            status_code=400,
            detail=("Contextual retrieval is disabled. " "Set CONTEXT_ENABLED=true to enable."),
        )

    if _reindex_state["is_running"]:
        raise HTTPException(
            status_code=409,
            detail="A reindex task is already running.",
        )

    col = request.collection_name or _REINDEX_DEFAULT_COLLECTION

    background_tasks.add_task(
        _reindex_with_context_task,
        collection_name=col,
        batch_size=request.batch_size,
    )

    return ReindexWithContextResponse(
        status="accepted",
        message=(f"Reindex task started for collection '{col}' " f"with batch_size={request.batch_size}"),
    )


@router.get("/reindex_with_context/status", response_model=ReindexWithContextStatusResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_reindex_with_context_status",
    error_code_prefix="KNOWLEDGE_VECTORIZATION",
)
async def get_reindex_with_context_status(
    _user: dict = Depends(get_current_user),
) -> dict:
    """Get status of the reindex_with_context background task.

    Issue #1761.
    """
    return dict(_reindex_state)
