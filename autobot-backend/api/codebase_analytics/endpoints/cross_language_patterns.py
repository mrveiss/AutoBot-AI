# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Cross-Language Pattern Detection API endpoints (Issue #244)

Provides endpoints to:
- Start a cross-language pattern analysis and follow it (#22612: it runs as a Celery task)
- Get DTO mismatches between backend/frontend
- Get validation duplications
- Get API contract mismatches
- Get semantic pattern matches

The read routes serve the last successful analysis of the requested source (#12356), from
whichever worker answers; see ``utils.cross_language_runs``. A store that cannot be read is a 503,
not "no analysis".
"""

import asyncio
from typing import Any, Awaitable

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse

from api.source_scope import SourceIdQuery
from auth_middleware import get_current_user
from autobot_shared.error_boundaries import ErrorCategory, bounded, with_error_handling
from autobot_shared.logging_manager import get_logger
from tasks.cross_language_tasks import run_cross_language_analysis_task
from utils import cross_language_runs as runs

from .shared import resolve_scan_root

logger = get_logger(__name__)

router = APIRouter()

_STORE_UNAVAILABLE = "The analysis task store is unavailable"
_NOT_STARTED = "The analysis could not be started"


async def _enqueue(task_id: str, source_id: str, use_llm: bool, use_cache: bool) -> None:
    """Hand the claimed run to Celery; give the claim back when the broker refuses it."""
    try:
        await asyncio.to_thread(
            run_cross_language_analysis_task.apply_async,
            args=[source_id, use_llm, use_cache],
            task_id=task_id,
            expires=runs.QUEUE_SECONDS,
        )
    except asyncio.CancelledError:
        await runs.abandon_analysis(source_id, task_id)
        raise
    except Exception as exc:
        logger.error("Cross-language analysis not enqueued: %s", type(exc).__name__)
        await runs.abandon_analysis(source_id, task_id)
        raise HTTPException(status_code=503, detail=_NOT_STARTED) from None
    await runs.keep_queued(source_id, task_id)


async def _read_store(read: Awaitable[Any]) -> Any:
    """The answer of a run-store read; 503 when the store cannot be read."""
    try:
        return await read
    except Exception as exc:
        logger.error("Cross-language run store not read: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail=_STORE_UNAVAILABLE) from None


async def _stored_analysis(source_id: str) -> "dict | None":
    """The stored analysis the read routes serve, or None when there is none."""
    return await _read_store(runs.latest_analysis(source_id, strict=True))


@router.post("/cross-language/analyze")
@bounded(60.0)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="run_cross_language_analysis",
    error_code_prefix="CODEBASE",
)
async def run_cross_language_analysis(
    source_id: SourceIdQuery,
    use_llm: bool = True,
    use_cache: bool = True,
) -> JSONResponse:
    """
    Start a cross-language pattern analysis and return its task at once (#22612).

    While one runs for the source, no second one is started: the running task is returned
    with ``already_running: true``. Follow it on ``/cross-language/status/{task_id}``.

    Args:
        use_llm: Whether to use LLM for semantic analysis (default: True)
        use_cache: Whether to cache results (default: True)
        source_id: The code source to scan (Issue #12356)
    """
    await resolve_scan_root(source_id)  # an unresolvable source is a 404 now, not a failed task later
    try:
        task_id, claimed = await runs.claim_analysis(source_id)
    except runs.RunStoreUnavailable:
        raise HTTPException(status_code=503, detail=_STORE_UNAVAILABLE) from None
    if claimed:
        await _enqueue(task_id, source_id, use_llm, use_cache)
    return JSONResponse(
        {"status": "running", "task_id": task_id, "source_id": source_id, "already_running": not claimed}
    )


@router.get("/cross-language/status/{task_id}", dependencies=[Depends(get_current_user)])
@bounded(60.0)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_cross_language_status",
    error_code_prefix="CODEBASE",
)
async def get_cross_language_status(task_id: str, source_id: SourceIdQuery) -> JSONResponse:
    """State of an analysis task of this source: running, completed, failed or unknown."""
    try:
        return JSONResponse(await runs.analysis_status(task_id, source_id))
    except runs.RunStoreUnavailable:
        raise HTTPException(status_code=503, detail=_STORE_UNAVAILABLE) from None


def _summary_of(analysis: dict) -> dict:
    """The summary block of a stored analysis (``CrossLanguageAnalysis.to_dict``)."""
    statistics = analysis["statistics"]
    return {
        "analysis_id": analysis["analysis_id"],
        "scan_timestamp": analysis["scan_timestamp"],
        "files_analyzed": analysis["files_analyzed"],
        "issues": {
            "critical": statistics["critical_issues"],
            "high": statistics["high_issues"],
            "medium": statistics["medium_issues"],
            "low": statistics["low_issues"],
            "total": statistics["total_patterns"],
        },
        "findings": {
            "dto_mismatches": len(analysis["dto_mismatches"]),
            "validation_duplications": len(analysis["validation_duplications"]),
            "api_contract_mismatches": len(analysis["api_contract_mismatches"]),
            "semantic_matches": len(analysis["pattern_matches"]),
        },
        "performance": analysis["performance"],
        "incomplete": analysis.get("incomplete", []),  # absent in results stored earlier
    }


@router.get("/cross-language/summary")
@bounded(60.0)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_cross_language_summary",
    error_code_prefix="CODEBASE",
)
async def get_cross_language_summary(
    source_id: SourceIdQuery,
) -> JSONResponse:
    """
    Get summary of latest cross-language analysis.

    Returns the last analysis if there is one, otherwise empty status; ``running_task_id`` names
    the run in progress, if any (#22612).
    Use POST /cross-language/analyze to trigger a new analysis.
    Issue #12356: Reads only the selected source's cached analysis.
    """
    analysis = await _stored_analysis(source_id)
    running_task_id = await _read_store(runs.analysis_holder(source_id))
    # "failed", "timed_out", "unfinished" or None: how the last run ended; nothing is said while one is going.
    problem = None if running_task_id else await _read_store(runs.last_run_problem(source_id))
    if analysis is None:
        # Return empty status instead of auto-running full analysis
        # Full analysis can take minutes and should only be triggered
        # via POST /analyze endpoint explicitly
        return JSONResponse(
            {
                "status": "empty",
                "source_id": source_id,
                "message": "No analysis available. Click 'Full Scan' to run analysis.",
                "has_cached_data": False,
                "running_task_id": running_task_id,
                "last_run_problem": problem,
            }
        )

    return JSONResponse(
        {
            "status": "success",
            "source_id": source_id,
            "has_cached_data": True,
            "running_task_id": running_task_id,
            "last_run_problem": problem,
            "summary": _summary_of(analysis),
        }
    )


@router.get("/cross-language/dto-mismatches")
@bounded(60.0)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_dto_mismatches",
    error_code_prefix="CODEBASE",
)
async def get_dto_mismatches(
    source_id: SourceIdQuery,
) -> JSONResponse:
    """
    Get DTO/type mismatches between backend and frontend.

    Returns mismatches where Python models and TypeScript interfaces differ.
    Issue #12356: Reads only the selected source's cached analysis.
    """
    analysis = await _stored_analysis(source_id)
    if analysis is None:
        return JSONResponse(
            {
                "status": "error",
                "source_id": source_id,
                "message": "No analysis available. Run /cross-language/analyze first.",
            },
            status_code=400,
        )

    return JSONResponse(
        {
            "status": "success",
            "source_id": source_id,
            "total": len(analysis["dto_mismatches"]),
            "mismatches": analysis["dto_mismatches"],
        }
    )


@router.get("/cross-language/validation-duplications")
@bounded(60.0)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_validation_duplications",
    error_code_prefix="CODEBASE",
)
async def get_validation_duplications(
    source_id: SourceIdQuery,
) -> JSONResponse:
    """
    Get duplicated validation logic across languages.

    Returns validation rules that exist in both Python and TypeScript.
    Issue #12356: Reads only the selected source's cached analysis.
    """
    analysis = await _stored_analysis(source_id)
    if analysis is None:
        return JSONResponse(
            {
                "status": "error",
                "source_id": source_id,
                "message": "No analysis available. Run /cross-language/analyze first.",
            },
            status_code=400,
        )

    return JSONResponse(
        {
            "status": "success",
            "source_id": source_id,
            "total": len(analysis["validation_duplications"]),
            "duplications": analysis["validation_duplications"],
        }
    )


@router.get("/cross-language/api-mismatches")
@bounded(60.0)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_api_contract_mismatches",
    error_code_prefix="CODEBASE",
)
async def get_api_contract_mismatches(
    source_id: SourceIdQuery,
) -> JSONResponse:
    """
    Get API contract mismatches between backend and frontend.

    Returns endpoints that are:
    - Orphaned (backend has, frontend doesn't call)
    - Missing (frontend calls, backend doesn't have)

    Issue #12356: Reads only the selected source's cached analysis.
    """
    analysis = await _stored_analysis(source_id)
    if analysis is None:
        return JSONResponse(
            {
                "status": "error",
                "source_id": source_id,
                "message": "No analysis available. Run /cross-language/analyze first.",
            },
            status_code=400,
        )

    mismatches = analysis["api_contract_mismatches"]
    orphaned = [m for m in mismatches if m["mismatch_type"] == "orphaned_endpoint"]
    missing = [m for m in mismatches if m["mismatch_type"] == "missing_endpoint"]

    return JSONResponse(
        {
            "status": "success",
            "source_id": source_id,
            "total": len(mismatches),
            "orphaned_count": len(orphaned),
            "missing_count": len(missing),
            "orphaned": orphaned,
            "missing": missing,
        }
    )


@router.get("/cross-language/semantic-matches")
@bounded(60.0)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_semantic_matches",
    error_code_prefix="CODEBASE",
)
async def get_semantic_matches(
    source_id: SourceIdQuery,
    min_similarity: float = 0.7,
    limit: int = 50,
) -> JSONResponse:
    """
    Get semantically similar patterns across languages.

    Returns patterns in Python that have similar counterparts in TypeScript,
    detected using LLM embeddings and ChromaDB vector search.

    Args:
        min_similarity: Minimum similarity score (0.0-1.0, default: 0.7)
        limit: Maximum number of matches to return (default: 50)
        source_id: Scope to the selected code source (Issue #12356)
    """
    analysis = await _stored_analysis(source_id)
    if analysis is None:
        return JSONResponse(
            {
                "status": "error",
                "source_id": source_id,
                "message": "No analysis available. Run /cross-language/analyze first.",
            },
            status_code=400,
        )

    # Filter by similarity threshold
    filtered_matches = [m for m in analysis["pattern_matches"] if m["similarity_score"] >= min_similarity]

    # Sort by similarity (highest first)
    filtered_matches.sort(key=lambda x: x["similarity_score"], reverse=True)

    # Limit results
    filtered_matches = filtered_matches[:limit]

    return JSONResponse(
        {
            "status": "success",
            "source_id": source_id,
            "total": len(filtered_matches),
            "min_similarity": min_similarity,
            "matches": filtered_matches,
        }
    )


@router.get("/cross-language/patterns")
@bounded(60.0)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_patterns_by_category",
    error_code_prefix="CODEBASE",
)
async def get_patterns_by_category(
    source_id: SourceIdQuery,
    category: str | None = None,
    severity: str | None = None,
    limit: int = 100,
) -> JSONResponse:
    """
    Get detected patterns filtered by category and/or severity.

    Args:
        category: Filter by category (api_contract, data_types, validation, etc.)
        severity: Filter by severity (critical, high, medium, low, info)
        limit: Maximum patterns to return (default: 100)
        source_id: Scope to the selected code source (Issue #12356)
    """
    analysis = await _stored_analysis(source_id)
    if analysis is None:
        return JSONResponse(
            {
                "status": "error",
                "source_id": source_id,
                "message": "No analysis available. Run /cross-language/analyze first.",
            },
            status_code=400,
        )

    patterns = analysis["patterns"]

    # Apply filters
    if category:
        patterns = [p for p in patterns if p["category"] == category]

    if severity:
        patterns = [p for p in patterns if p["severity"] == severity]

    # Limit results
    patterns = patterns[:limit]

    return JSONResponse(
        {
            "status": "success",
            "source_id": source_id,
            "total": len(patterns),
            "filters": {
                "category": category,
                "severity": severity,
            },
            "patterns": patterns,
        }
    )


@router.post("/cross-language/clear-cache")
@bounded(60.0)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="clear_cross_language_cache",
    error_code_prefix="CODEBASE",
)
async def clear_cross_language_cache(
    source_id: SourceIdQuery,
) -> JSONResponse:
    """
    Clear the cross-language analysis cache.

    Call this after making code changes to get fresh results.
    Issue #12356: Clears only the requested source's entry so clearing one
    project's cache does not evict another project's cached analysis.
    """
    try:
        await runs.clear_latest(source_id)
    except runs.RunStoreUnavailable:
        raise HTTPException(status_code=503, detail=_STORE_UNAVAILABLE) from None

    return JSONResponse(
        {
            "status": "success",
            "source_id": source_id,
            "message": "Cross-language analysis cache cleared",
        }
    )
