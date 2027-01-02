# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Code Search API

High-performance code search endpoints using NPU acceleration and Redis indexing.
Includes advanced codebase analytics for usage statistics and reusability detection.
"""

import asyncio
import os
from typing import List

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse

from agents.npu_code_search_agent import (
    get_npu_code_search,
    index_project,
    search_codebase,
)
from agents.npu_code_search_scan import REGEX_NOT_OFFERED, index_failed
from api.code_search_declarations import analyze_all_declarations, build_declarations_summary, name_files_from
from api.code_search_duplicates import build_duplicate_candidate, build_duplicates_response, under_folder
from api.code_search_examples import SEARCH_EXAMPLES_DATA
from api.code_search_refactor import REFACTOR_SUGGESTIONS, build_refactor_response
from api.codebase_analytics.endpoints.shared import authorize_source_access, bind_root_to_source
from api.embedding_refusal import reraise_http_or_refusal
from api.schemas_code import (
    CodeAnalyticsRequest,
    CodeSearchCacheClearResultResponse,
    CodeSearchDeclarationsResultResponse,
    CodeSearchDuplicatesResultResponse,
    CodeSearchExamplesResultResponse,
    CodeSearchGetResponse,
    CodeSearchIndexRequest,
    CodeSearchIndexResultResponse,
    CodeSearchRefactorSuggestionsResultResponse,
    CodeSearchRequest,
    CodeSearchSearchResultResponse,
    CodeSearchStatsResultResponse,
    CodeSearchStatusResultResponse,
)
from api.schemas_common import DataResponse
from api.source_scope import SourceIdQuery, source_scoped_prefix
from auth_middleware import check_admin_permission, get_current_user
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_redis_client
from autobot_shared.singleton_factory import lazy_singleton
from knowledge.search_filters import caller_principal

router = APIRouter(dependencies=[Depends(get_current_user)])
logger = get_logger(__name__)

# Issue #380: Module-level frozenset for valid search types
_VALID_SEARCH_TYPES = frozenset({"semantic", "exact", "element"})


_SUPPORTED_LANGUAGES = (
    "python",
    "javascript",
    "typescript",
    "java",
    "cpp",
    "c",
    "csharp",
    "ruby",
    "go",
    "rust",
    "php",
    "swift",
    "kotlin",
    "scala",
    "bash",
    "yaml",
    "json",
    "html",
    "css",
    "sql",
    "markdown",
)


_get_code_search_agent = lazy_singleton(get_npu_code_search)


def _index_response(result: dict) -> JSONResponse:
    """Map an index run's result to its HTTP response."""
    if result["status"] == "success" and not index_failed(result):
        content = {
            "message": "Codebase indexed successfully",
            "indexed_files": result["indexed_files"],
            "execution_time": result["execution_time"],
            "skipped_files": result.get("skipped_files", 0),
            "failed_files": result.get("failed_files", 0),
            "errors": result.get("errors", []),
        }
        return JSONResponse(status_code=200, content=content)
    if result["status"] == "already_indexed":
        content = {
            "message": "Codebase already indexed",
            "index_key": result["index_key"],
            "note": "Use force_reindex=true to re-index",
        }
        return JSONResponse(status_code=200, content=content)
    content = {"error": "Indexing failed", "details": result.get("error", "No file could be indexed")}
    return JSONResponse(status_code=500, content=content)


def _serialize_search_result(result) -> dict:
    """One search hit as its JSON-serialisable response shape."""
    return {
        "file_path": result.file_path,
        "content": result.content,
        "line_number": result.line_number,
        "confidence": result.confidence,
        "context_lines": result.context_lines,
        "metadata": result.metadata,
    }


@router.post("/index", response_model=DataResponse[CodeSearchIndexResultResponse])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="index_codebase",
    error_code_prefix="CODE_SEARCH",
)
async def index_codebase(
    request: CodeSearchIndexRequest, user=Depends(get_current_user), _: bool = Depends(check_admin_permission)
):
    """
    Index a codebase for fast searching.

    This endpoint indexes all supported code files in the specified directory,
    creating optimized data structures for fast searching.
    """
    await authorize_source_access(request.source_id, user)  # outside the try: a 404 must stay a 404
    root = await bind_root_to_source(request.source_id, request.root_path)  # the root must belong to the source
    try:
        logger.info("Starting codebase indexing: %s", request.root_path)

        result = await index_project(root, request.force_reindex, source_id=request.source_id)

        return _index_response(result)

    except Exception as e:
        logger.error("Indexing endpoint error: %s", e)
        raise HTTPException(status_code=500, detail="Indexing failed")


@router.post("/search", response_model=DataResponse[CodeSearchSearchResultResponse])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="search_code",
    error_code_prefix="CODE_SEARCH",
)
async def search_code(request: CodeSearchRequest, user=Depends(get_current_user)):
    """Search through indexed code. Supports multiple search types:
    - semantic: AI-powered semantic similarity search (NPU-accelerated when available)
    - exact: Exact string matching (`regex` is refused with 400: a typed pattern cannot be time-limited)
    - element: Search for specific code elements (functions, classes, etc.)
    """
    await authorize_source_access(request.source_id, user)  # outside the try: a 404 must stay a 404
    try:
        logger.info("Code search: '%s' (type: %s)", request.query, request.search_type)

        if request.search_type == "regex":
            raise HTTPException(status_code=400, detail=REGEX_NOT_OFFERED)
        # Validate search type (Issue #380: use module-level constant)
        if request.search_type not in _VALID_SEARCH_TYPES:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid search_type. Must be one of: {sorted(_VALID_SEARCH_TYPES)}",
            )

        results = await search_codebase(
            source_id=request.source_id,
            query=request.query,
            search_type=request.search_type,
            language=request.language,
            max_results=request.max_results,
            principal=caller_principal(user),  # the knowledge-base tier reads as this user (#16654)
        )
        # Get search statistics
        stats = _get_code_search_agent().get_search_stats()

        # Convert results to serializable format
        serialized_results = [_serialize_search_result(result) for result in results]

        return JSONResponse(
            status_code=200,
            content={
                "results": serialized_results,
                "stats": {
                    "total_results": len(serialized_results),
                    "search_time_ms": stats.search_time_ms,
                    "npu_acceleration_used": stats.npu_acceleration_used,
                    "redis_cache_hit": stats.redis_cache_hit,
                },
                "query": request.query,
                "search_type": request.search_type,
                "language_filter": request.language,
            },
        )

    except Exception as e:
        reraise_http_or_refusal(e)  # 400 stays 400; an index to build first is a 409
        logger.error("Search endpoint error: %s", e)
        raise HTTPException(status_code=500, detail="Search failed")


@router.get("/search", response_model=CodeSearchGetResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="search_code_get",
    error_code_prefix="CODE_SEARCH",
)
async def search_code_get(
    source_id: SourceIdQuery,
    user=Depends(get_current_user),
    q: str = Query(..., description="Search query"),
    type: str = Query("semantic", description="Search type"),
    lang: str | None = Query(None, description="Programming language filter"),
    max: int = Query(20, description="Maximum results", le=100),
):
    """
    GET endpoint for code search (convenience method).

    Query parameters:
    - q: Search query (required)
    - type: Search type (semantic, exact, element)
    - lang: Language filter (python, javascript, etc.)
    - max: Maximum number of results (1-100)
    """
    request = CodeSearchRequest(query=q, source_id=source_id, search_type=type, language=lang, max_results=max)
    return await search_code(request, user)


@router.get("/status", response_model=DataResponse[CodeSearchStatusResultResponse])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_search_status",
    error_code_prefix="CODE_SEARCH",
)
async def get_search_status(source_id: SourceIdQuery, user=Depends(get_current_user)):
    """
    Get code search system status for ONE source (#20402).

    Returns information about indexed files, NPU availability,
    language distribution, and cache statistics.
    """
    await authorize_source_access(source_id, user)  # outside the try: a 404 must stay a 404
    try:
        status = await _get_code_search_agent().get_index_status(source_id)

        return JSONResponse(
            status_code=200,
            content={
                "status": "operational",
                "index_status": status,
                "capabilities": {
                    "npu_acceleration": status.get("npu_available", False),
                    "redis_indexing": True,
                    "supported_search_types": ["semantic", "exact", "element"],
                    "supported_languages": list(_SUPPORTED_LANGUAGES),
                },
            },
        )

    except Exception as e:
        logger.error("Status endpoint error: %s", e)
        raise HTTPException(status_code=500, detail="Status check failed")


@router.delete("/cache", response_model=DataResponse[CodeSearchCacheClearResultResponse])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="clear_search_cache",
    error_code_prefix="CODE_SEARCH",
)
async def clear_search_cache(_: bool = Depends(check_admin_permission)):
    """
    Clear the search cache.

    This removes all cached search results to free memory
    and ensure fresh results on next search.
    """
    try:
        result = await _get_code_search_agent().clear_cache()

        if result["status"] == "success":
            return JSONResponse(
                status_code=200,
                content={
                    "message": "Search cache cleared successfully",
                    "keys_deleted": result["keys_deleted"],
                },
            )
        else:
            return JSONResponse(
                status_code=500,
                content={
                    "error": "Failed to clear cache",
                    "details": result.get("error", "Unknown error"),
                },
            )

    except Exception as e:
        logger.error("Cache clear endpoint error: %s", e)
        raise HTTPException(status_code=500, detail="Cache clear failed")


@router.get("/examples", response_model=DataResponse[CodeSearchExamplesResultResponse])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_search_examples",
    error_code_prefix="CODE_SEARCH",
)
async def get_search_examples():
    """
    Get example search queries and usage patterns.

    Issue #281: Refactored to use module-level SEARCH_EXAMPLES_DATA constant.
    Reduced from 111 lines to ~10 lines.
    """
    # Issue #281: Use module-level constant for search examples
    return JSONResponse(status_code=200, content=SEARCH_EXAMPLES_DATA)


# Advanced Codebase Analytics Endpoints


def _build_similar_block_entry(result, project: str) -> dict:
    """
    Build a single similar block entry from a search result.

    Issue #281: Extracted from find_code_duplicates to reduce function length
    and improve readability of result processing.

    Args:
        result: Search result with file_path, line_number, content, etc.
        project: The source's root; the entry names the file relative to it

    Returns:
        Dict with formatted block entry for duplicate detection
    """
    return {
        "file_path": os.path.relpath(os.path.join(project, result.file_path), project),
        "line_number": result.line_number,
        "content": (result.content[:200] + "..." if len(result.content) > 200 else result.content),
        "confidence": result.confidence,
        "context": result.context_lines[:3],  # First 3 context lines
    }


# Issue #380: Module-level tuple for common duplicate detection patterns
_DUPLICATE_DETECTION_PATTERNS = (
    "error handling",
    "validation logic",
    "database connection",
    "api request",
    "file processing",
    "configuration loading",
    "logging setup",
    "authentication",
    "data transformation",
    "utility function",
)


#: The search covers the whole source, so more is read than listed: the folder is picked out afterwards.
_DUPLICATE_MATCHES_READ = 200
_DUPLICATE_MATCHES_LISTED = 20


async def _search_pattern_for_duplicates(pattern: str, source_id: str, folder: str, project: str) -> dict | None:
    """
    Search for duplicates matching a pattern.

    Issue #665: Extracted from find_code_duplicates.

    Args:
        pattern: Pattern to search for
        folder: Only matches under it count
        project: The source's root

    Returns:
        Duplicate candidate dict if multiple similar blocks found, None otherwise
    """
    found = await search_codebase(
        query=pattern, search_type="semantic", max_results=_DUPLICATE_MATCHES_READ, source_id=source_id
    )
    results = under_folder(found, folder, project)[:_DUPLICATE_MATCHES_LISTED]

    if len(results) <= 1:
        return None

    similar_blocks = [_build_similar_block_entry(result, project) for result in results]

    if len(similar_blocks) > 1:
        return build_duplicate_candidate(pattern, similar_blocks)

    return None


@router.post("/analytics/declarations", response_model=DataResponse[CodeSearchDeclarationsResultResponse])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="analyze_declarations",
    error_code_prefix="CODE_SEARCH",
)
async def analyze_declarations(request: CodeAnalyticsRequest, user=Depends(get_current_user)):
    """
    Analyze codebase declarations for usage statistics and reusability potential.

    Returns detailed statistics about functions, classes, imports, variables and their usage
    patterns across the codebase. A type named in `summary.capped_pattern_types` has more
    definitions than were counted.
    """
    await authorize_source_access(request.source_id, user)  # outside the try: a 404 must stay a 404
    root = await bind_root_to_source(request.source_id, request.root_path)  # the root must belong to the source
    project = await bind_root_to_source(request.source_id, None)  # the answer names files relative to it
    try:
        logger.info("Starting declaration analysis for: %s", request.root_path)

        index_result = await index_project(root, force_reindex=False, source_id=request.source_id)
        if index_failed(index_result):
            raise HTTPException(status_code=500, detail="Failed to index codebase")

        agent = _get_code_search_agent()
        analysis_results, capped, files = await analyze_all_declarations(agent, request.source_id, root)
        name_files_from(analysis_results, project)

        return JSONResponse(
            status_code=200,
            content=build_declarations_summary(analysis_results, capped, files, request.root_path, request.source_id),
        )

    except Exception as e:
        logger.error("Declaration analysis error: %s", e)
        raise HTTPException(status_code=500, detail="Analysis failed")


@router.post("/analytics/duplicates", response_model=DataResponse[CodeSearchDuplicatesResultResponse])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="find_code_duplicates",
    error_code_prefix="CODE_SEARCH",
)
async def find_code_duplicates(request: CodeAnalyticsRequest, user=Depends(get_current_user)):
    """Find potential code duplicates and similar patterns for refactoring opportunities.
    Issue #665: Refactored from 85 lines to use extracted helper methods.
    Issue #380: Uses module-level constant for patterns.

    Uses semantic search to identify similar code blocks that could be refactored
    into reusable functions or modules.
    """
    await authorize_source_access(request.source_id, user)  # outside the try: a 404 must stay a 404
    root = await bind_root_to_source(request.source_id, request.root_path)  # the root must belong to the source
    project = await bind_root_to_source(request.source_id, None)  # the answer names files relative to it
    try:
        logger.info("Starting duplicate detection for: %s", request.root_path)

        index_result = await index_project(root, force_reindex=False, source_id=request.source_id)
        if index_failed(index_result):
            raise HTTPException(status_code=500, detail="Failed to index codebase")

        # Search patterns for duplicates (Issue #665: uses helper)
        duplicate_candidates = []
        for pattern in _DUPLICATE_DETECTION_PATTERNS:
            candidate = await _search_pattern_for_duplicates(pattern, request.source_id, root, project)
            if candidate:
                duplicate_candidates.append(candidate)

        duplicate_candidates.sort(key=lambda x: x["refactor_priority"], reverse=True)

        return JSONResponse(
            status_code=200,
            content=build_duplicates_response(
                len(_DUPLICATE_DETECTION_PATTERNS), duplicate_candidates, request.root_path, request.source_id
            ),
        )

    except Exception as e:
        reraise_http_or_refusal(e)
        logger.error("Duplicate detection error: %s", e)
        raise HTTPException(status_code=500, detail="Duplicate detection failed")


def _statistics_recommendations(index_status: dict) -> List[str]:
    """Performance recommendations for an index of this size and language mix."""
    recommendations = []
    total_files = index_status.get("total_files_indexed", 0)
    if total_files > 1000:
        recommendations.append("Large codebase detected - NPU acceleration recommended")
    if total_files > 5000:
        recommendations.append("Very large codebase - consider incremental indexing")
    if len(index_status.get("languages", {})) > 5:
        recommendations.append("Multi-language codebase - use language filters for targeted searches")
    return recommendations


@router.get("/analytics/stats", response_model=DataResponse[CodeSearchStatsResultResponse])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_codebase_statistics",
    error_code_prefix="CODE_SEARCH",
)
async def get_codebase_statistics(source_id: SourceIdQuery, user=Depends(get_current_user)):
    """
    Get comprehensive statistics of ONE source's Redis index (#20402).

    Returns language distribution, file types, complexity metrics,
    and usage patterns across the indexed codebase.
    """
    await authorize_source_access(source_id, user)  # outside the try: a 404 must stay a 404
    try:
        # Get current index status
        index_status = await _get_code_search_agent().get_index_status(source_id)

        if index_status.get("status") == "error":  # a store failure is not "nothing indexed"
            raise HTTPException(status_code=500, detail="Statistics failed")
        if not index_status.get("total_files_indexed", 0) > 0:
            raise HTTPException(
                status_code=404,
                detail="No codebase currently indexed. Use /code_search/index first.",
            )

        # Get Redis statistics
        redis_client = get_redis_client()

        # Get all index keys
        # Issue #361 - avoid blocking
        index_pattern = f"{source_scoped_prefix(_get_code_search_agent().index_prefix, source_id)}*"
        index_keys = await asyncio.to_thread(redis_client.keys, index_pattern)

        stats = {
            "index_statistics": index_status,
            "redis_keys": len(index_keys),
            "search_performance": {
                "npu_available": index_status.get("npu_available", False),
                "cache_efficiency": "Redis-powered indexing active",
                "supported_languages": index_status.get("languages", {}),
            },
            "recommendations": _statistics_recommendations(index_status),
        }

        return JSONResponse(status_code=200, content=stats)

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Statistics error: %s", e)
        raise HTTPException(status_code=500, detail="Statistics failed")


@router.post(
    "/analytics/refactor-suggestions", response_model=DataResponse[CodeSearchRefactorSuggestionsResultResponse]
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_refactor_suggestions",
    error_code_prefix="CODE_SEARCH",
)
async def get_refactor_suggestions(request: CodeAnalyticsRequest, user=Depends(get_current_user)):
    """
    Generate intelligent refactoring suggestions based on codebase analysis.

    Issue #665: Refactored to use module-level constants for suggestions.

    Analyzes code patterns, usage statistics, and complexity to suggest
    specific refactoring opportunities for improved maintainability.
    """
    await authorize_source_access(request.source_id, user)  # outside the try: a 404 must stay a 404
    await bind_root_to_source(request.source_id, request.root_path)  # the root must belong to the source
    try:
        logger.info("Generating refactor suggestions for: %s", request.root_path)

        # Get declaration analysis (for future integration)
        await analyze_declarations(request, user)

        # Get duplicate analysis (for future integration)
        await find_code_duplicates(request, user)

        # Issue #665: module-level suggestions constant + response helper
        content = build_refactor_response(request.root_path, list(REFACTOR_SUGGESTIONS))
        return JSONResponse(status_code=200, content=content)

    except HTTPException:
        raise  # a root-binding 404 or registry 503 from the analyses below is the answer, not a 500
    except Exception as e:
        logger.error("Refactor suggestions error: %s", e)
        raise HTTPException(status_code=500, detail="Suggestions failed")
