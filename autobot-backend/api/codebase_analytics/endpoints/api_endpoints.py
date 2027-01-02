# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
API Endpoint Checker endpoints for codebase analytics (Issue #527)

Provides endpoints to:
- List all backend API endpoints
- List all frontend API calls
- Get endpoint coverage analysis
- Find orphaned endpoints (unused)
- Find missing endpoints (called but not defined)
"""

import asyncio
import threading
from pathlib import Path
from typing import Dict

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from api.source_scope import SourceIdQuery, require_source_id
from autobot_shared.error_boundaries import ErrorCategory, bounded, with_error_handling
from autobot_shared.logging_manager import get_logger
from utils.cancel_tokens import new_cancel_token, run_cancellable
from utils.last_analysis_results import AnalysisSection, remember_result

from ..api_endpoint_scanner import APIEndpointChecker
from ..models import APIEndpointAnalysis
from .shared import resolve_scan_root

logger = get_logger(__name__)

router = APIRouter()

# Cache for analysis results (simple in-memory cache).
# Issue #12330: Keyed by source_id (never a shared sentinel, #20513) to prevent cross-project
# leakage -- a single global "latest" entry returned one project's endpoint
# coverage for every other selected source.
_analysis_cache: Dict[str, APIEndpointAnalysis] = {}
# Lock for thread-safe access to _analysis_cache (Issue #559)
_analysis_cache_lock = asyncio.Lock()


def _cache_key(source_id: str) -> str:
    """Cache key for a source. Issue #12330: scope per project, not global (#20513: never a shared sentinel)."""
    return require_source_id(source_id, "endpoint-analysis cache key")


def _get_checker(
    project_root: Path | None = None,
    cancel_token: threading.Event | None = None,
) -> APIEndpointChecker:
    """Get or create the API endpoint checker instance.

    Issue #12330: Bind the checker to the requested source's root so it scans
    the selected project rather than AutoBot's own root.
    Issue #14256: cancel_token is threaded through so a route deadline stops
    the scan, not only the wait -- these routes dispatch via
    ``asyncio.to_thread`` (the default executor), the same unmitigated shape
    as ``report.py``'s ``_get_api_endpoint_analysis`` before that fix.
    """
    return APIEndpointChecker(project_root=project_root, cancel_token=cancel_token)


def _full_analysis_body(source_id: str, analysis: APIEndpointAnalysis) -> dict:
    """What ``/endpoint-analysis`` answers, and what is kept as the source's last result (#20491)."""
    return {"status": "success", "source_id": source_id, "analysis": analysis.model_dump(mode="json")}


async def _keep_analysis(source_id: str, analysis: APIEndpointAnalysis) -> dict:
    """Keep *analysis* as the source's last result; the body that was kept."""
    body = _full_analysis_body(source_id, analysis)
    await remember_result(AnalysisSection.API_ENDPOINTS, source_id, body)
    return body


async def _get_or_run_analysis(source_id: str) -> APIEndpointAnalysis:
    return (await _analysis_and_body(source_id))[0]


async def _analysis_and_body(source_id: str) -> tuple[APIEndpointAnalysis, dict | None]:
    """Return cached analysis for a source, or run it scoped to that source.

    Issue #12330: Both the cache lookup and a cache-miss analysis are scoped to
    the resolved source root so no two projects share results.
    """
    key = _cache_key(source_id)
    # Resolve first: a source whose checkout is gone is a 404 even when a result is cached.
    root = await resolve_scan_root(source_id)
    async with _analysis_cache_lock:
        cached = _analysis_cache.get(key)
    if cached is not None:
        return cached, None

    cancel_token = new_cancel_token()
    checker = _get_checker(root, cancel_token=cancel_token)
    # Issue #14256: default executor (``None``), cancellably -- was a bare
    # ``asyncio.to_thread`` with nothing to stop the scan once running.
    analysis = await run_cancellable(
        None,
        checker.run_full_analysis,
        operation="api_endpoint_analysis",
        cancel_token=cancel_token,
    )

    async with _analysis_cache_lock:
        _analysis_cache[key] = analysis
    return analysis, await _keep_analysis(source_id, analysis)


@router.get("/api-endpoints")
@bounded(60.0)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_api_endpoints",
    error_code_prefix="CODEBASE",
)
async def get_api_endpoints(
    source_id: SourceIdQuery,
) -> JSONResponse:
    """
    Get all backend API endpoints.

    Returns list of all FastAPI route definitions found in the backend.
    Issue #12330: Scoped to the selected source's clone path.
    """
    root = await resolve_scan_root(source_id)
    cancel_token = new_cancel_token()
    checker = _get_checker(root, cancel_token=cancel_token)
    endpoints = await run_cancellable(
        None,
        checker.get_backend_endpoints,
        operation="get_backend_endpoints",
        cancel_token=cancel_token,
    )

    return JSONResponse(
        {
            "status": "success",
            "source_id": source_id,
            "total": len(endpoints),
            "endpoints": [ep.model_dump() for ep in endpoints],
        }
    )


@router.get("/api-calls")
@bounded(60.0)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_frontend_api_calls",
    error_code_prefix="CODEBASE",
)
async def get_frontend_api_calls(
    source_id: SourceIdQuery,
) -> JSONResponse:
    """
    Get all frontend API calls.

    Returns list of all API calls found in frontend TypeScript/Vue files.
    Issue #12330: Scoped to the selected source's clone path.
    """
    root = await resolve_scan_root(source_id)
    cancel_token = new_cancel_token()
    checker = _get_checker(root, cancel_token=cancel_token)
    calls = await run_cancellable(
        None,
        checker.get_frontend_calls,
        operation="get_frontend_calls",
        cancel_token=cancel_token,
    )

    return JSONResponse(
        {
            "status": "success",
            "source_id": source_id,
            "total": len(calls),
            "api_calls": [call.model_dump() for call in calls],
        }
    )


@router.get("/endpoint-coverage")
@bounded(60.0)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_endpoint_coverage",
    error_code_prefix="CODEBASE",
)
async def get_endpoint_coverage(
    source_id: SourceIdQuery,
) -> JSONResponse:
    """
    Get full API endpoint coverage analysis.

    Returns comprehensive analysis including:
    - Total backend endpoints
    - Total frontend calls
    - Used endpoints (with call counts)
    - Orphaned endpoints (unused)
    - Missing endpoints (called but not defined)
    - Coverage percentage

    Issue #12330: Analysis is scoped to the selected source's clone path and
    cached per-source so one project's coverage never leaks into another's.
    """
    analysis = await _get_or_run_analysis(source_id)

    return JSONResponse(
        {
            "status": "success",
            "source_id": source_id,
            "summary": {
                "backend_endpoints": analysis.backend_endpoints,
                "frontend_calls": analysis.frontend_calls,
                "used_endpoints": analysis.used_endpoints,
                "orphaned_endpoints": analysis.orphaned_endpoints,
                "missing_endpoints": analysis.missing_endpoints,
                "coverage_percentage": analysis.coverage_percentage,
            },
            "scan_timestamp": analysis.scan_timestamp,
        }
    )


@router.get("/endpoint-analysis")
@bounded(60.0)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_endpoint_analysis_full",
    error_code_prefix="CODEBASE",
)
async def get_endpoint_analysis_full(
    source_id: SourceIdQuery,
) -> JSONResponse:
    """
    Get complete API endpoint analysis with all details.

    Returns full analysis including all endpoints, calls, and mismatches.
    Use /endpoint-coverage for a summary only.
    Issue #12330: Scoped and cached per source.
    """
    analysis, body = await _analysis_and_body(source_id)

    return JSONResponse(body or _full_analysis_body(source_id, analysis))


@router.get("/orphaned-endpoints")
@bounded(60.0)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_orphaned_endpoints",
    error_code_prefix="CODEBASE",
)
async def get_orphaned_endpoints(
    source_id: SourceIdQuery,
) -> JSONResponse:
    """
    Get orphaned endpoints (defined but never called).

    These are backend endpoints that have no matching frontend calls.
    They may be unused code that can be removed.
    Issue #12330: Scoped and cached per source.
    """
    analysis = await _get_or_run_analysis(source_id)

    return JSONResponse(
        {
            "status": "success",
            "source_id": source_id,
            "total": len(analysis.orphaned),
            "orphaned_endpoints": [ep.model_dump() for ep in analysis.orphaned],
        }
    )


@router.get("/missing-endpoints")
@bounded(60.0)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_missing_endpoints",
    error_code_prefix="CODEBASE",
)
async def get_missing_endpoints(
    source_id: SourceIdQuery,
) -> JSONResponse:
    """
    Get missing endpoints (called but not defined).

    These are frontend API calls that have no matching backend endpoint.
    They may indicate bugs or deprecated endpoint usage.
    Issue #12330: Scoped and cached per source.
    """
    analysis = await _get_or_run_analysis(source_id)

    return JSONResponse(
        {
            "status": "success",
            "source_id": source_id,
            "total": len(analysis.missing),
            "missing_endpoints": [ep.model_dump() for ep in analysis.missing],
        }
    )


@router.get("/used-endpoints")
@bounded(60.0)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_used_endpoints",
    error_code_prefix="CODEBASE",
)
async def get_used_endpoints(
    source_id: SourceIdQuery,
) -> JSONResponse:
    """
    Get actively used endpoints with their call counts.

    Returns endpoints that are both defined in backend and called from frontend.
    Issue #12330: Scoped and cached per source.
    """
    analysis = await _get_or_run_analysis(source_id)

    # Sort by call count (most used first)
    sorted_used = sorted(
        analysis.used,
        key=lambda x: x.call_count,
        reverse=True,
    )

    return JSONResponse(
        {
            "status": "success",
            "source_id": source_id,
            "total": len(sorted_used),
            "used_endpoints": [
                {
                    "endpoint": u.endpoint.model_dump(),
                    "call_count": u.call_count,
                    "callers": [c.model_dump() for c in u.callers[:5]],  # Limit callers
                }
                for u in sorted_used
            ],
        }
    )


@router.post("/refresh-endpoint-cache")
@bounded(60.0)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="refresh_endpoint_cache",
    error_code_prefix="CODEBASE",
)
async def refresh_endpoint_cache(
    source_id: SourceIdQuery,
) -> JSONResponse:
    """
    Force refresh the endpoint analysis cache for a source.

    Call this after making code changes to get updated results.
    Issue #12330: Rebuilds only the requested source's entry, scoped to that
    source's clone path, so refreshing one project does not evict or overwrite
    another project's cached analysis.
    """
    root = await resolve_scan_root(source_id)
    cancel_token = new_cancel_token()
    checker = _get_checker(root, cancel_token=cancel_token)
    analysis = await run_cancellable(
        None,
        checker.run_full_analysis,
        operation="refresh_endpoint_cache",
        cancel_token=cancel_token,
    )

    # Update cache (thread-safe, Issue #559)
    async with _analysis_cache_lock:
        _analysis_cache[_cache_key(source_id)] = analysis
    await _keep_analysis(source_id, analysis)

    return JSONResponse(
        {
            "status": "success",
            "source_id": source_id,
            "message": "Endpoint cache refreshed",
            "summary": {
                "backend_endpoints": analysis.backend_endpoints,
                "frontend_calls": analysis.frontend_calls,
                "coverage_percentage": analysis.coverage_percentage,
            },
        }
    )
