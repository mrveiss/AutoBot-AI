# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Code Analysis Analytics API Module
Provides code analysis and quality assessment endpoints
Extracted from analytics.py to maintain <20 functions per file
"""

import asyncio
import threading
from datetime import datetime, timezone

from fastapi import APIRouter, Depends

from api.analytics_code_cache import SOURCE_SCOPED, cached_source_count, get_cached_analysis, run_source_analysis
from api.analytics_code_quality import (
    MAINTAINABILITY_SCORES,
    apply_analysis_to_assessment,
    quality_recommendations,
    security_problem_filter,
)
from api.codebase_analytics.endpoints.shared import resolve_scan_root
from api.schemas_analytics import (
    AnalyticsCodeCommunicationChainsResponse,
    AnalyticsCodeIndexResponse,
    AnalyticsCodeQualityAssessmentResponse,
    AnalyticsCodeQualityMetricsResponse,
    AnalyticsCodeQualityScoreResponse,
    AnalyticsCodeStatusResponse,
    CodeAnalysisRequest,
)
from api.source_scope import SourceIdQuery, require_source_id
from auth_middleware import check_admin_permission
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from code_intelligence.shared.scoring import get_grade_from_score
from utils.chroma_paging import METADATA_PAGE_SIZE, iter_collection_pages_sync

# Import shared analytics controller from analytics module
# This will be set after analytics.py is updated
analytics_controller = None
analytics_state = None

# Thread-safe lock for global state modifications (Issue #481 - race condition fix)
_analytics_deps_lock = threading.Lock()

logger = get_logger(__name__)
router = APIRouter(tags=["analytics", "code-analysis"])


def set_analytics_dependencies(controller, state):
    """Set dependencies from main analytics module (thread-safe)"""
    global analytics_controller, analytics_state
    with _analytics_deps_lock:
        analytics_controller = controller
        analytics_state = state


# --- Code analysis integration endpoints ---


@router.post("/code/index", response_model=AnalyticsCodeIndexResponse, dependencies=SOURCE_SCOPED)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="index_codebase",
    error_code_prefix="ANALYTICS_CODE",
)
async def index_codebase(
    request: CodeAnalysisRequest,
    source_id: SourceIdQuery,
    admin_check: bool = Depends(check_admin_permission),
):
    """
    Trigger codebase indexing and analysis

    Issue #744: Requires admin authentication.
    """
    # The scan target is the source's own checkout, never a caller-supplied path (#22198).
    root = await resolve_scan_root(require_source_id(source_id, "index request"))
    request = request.model_copy(update={"target_path": str(root)})
    results = await analytics_controller.perform_code_analysis(request, source_id)

    return {
        "status": "completed",
        "request": request.dict(),
        "results": results,
        "cached_for_reuse": True,
    }


async def _add_tool_details(status: dict, tools_available: dict) -> None:
    """Add path details of the available analysis tools to ``status``."""
    # Issue #358 - avoid blocking (reuse exists checks from the caller)
    if tools_available["code_analysis_suite"]:
        # Issue #358 - use lambda to defer glob execution to thread
        scripts_available = await asyncio.to_thread(
            lambda: list(analytics_controller.code_analysis_path.glob("scripts/*.py"))
        )
        status["code_analysis_suite"] = {
            "path": str(analytics_controller.code_analysis_path),
            "scripts_available": scripts_available,
        }

    if tools_available["code_index_mcp"]:
        # Issue #358 - avoid blocking
        config_path = analytics_controller.code_index_path / "pyproject.toml"
        config_available = await asyncio.to_thread(config_path.exists)
        status["code_index_mcp"] = {
            "path": str(analytics_controller.code_index_path),
            "config_available": config_available,
        }


@router.get("/code/status", response_model=AnalyticsCodeStatusResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_code_analysis_status",
    error_code_prefix="ANALYTICS_CODE",
)
async def get_code_analysis_status(
    admin_check: bool = Depends(check_admin_permission),
):
    """
    Get current code analysis status and capabilities

    Issue #744: Requires admin authentication.
    """
    tools_available = await analytics_controller.code_tools_available()
    status = {
        "tools_available": tools_available,
        "last_analysis_time": analytics_state.get("last_analysis_time"),
        "cache_status": {
            "has_cached_results": bool(analytics_state.get("code_analysis_cache")),  # any source
            "cached_source_count": cached_source_count(analytics_state),
            "cache_timestamp": analytics_state.get("last_analysis_time"),
        },
        "supported_analysis_types": ["full", "incremental", "communication_chains"],
    }

    await _add_tool_details(status, tools_available)

    return status


@router.get("/quality/assessment", response_model=AnalyticsCodeQualityAssessmentResponse, dependencies=SOURCE_SCOPED)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_code_quality_assessment",
    error_code_prefix="ANALYTICS_CODE",
)
async def get_code_quality_assessment(
    source_id: SourceIdQuery,
    admin_check: bool = Depends(check_admin_permission),
):
    """
    Get comprehensive code quality assessment for frontend dashboard

    Issue #744: Requires admin authentication.
    """
    # Get cached analysis or trigger new one
    cached_analysis = get_cached_analysis(analytics_state, source_id)

    # Default quality scores
    quality_assessment = {
        "overall_score": 75,
        "maintainability": 80,
        "testability": 70,
        "documentation": 65,
        "complexity": 85,
        "security": 75,
        "performance": 80,
        "timestamp": datetime.now(tz=timezone.utc).isoformat(),
    }

    # If we have cached analysis, use it
    if cached_analysis and "code_analysis" in cached_analysis:
        apply_analysis_to_assessment(quality_assessment, cached_analysis["code_analysis"])

    return quality_assessment


def _build_quality_metrics(cached_analysis: dict) -> dict:
    """Extract quality metrics from a cached analysis (split from get_code_quality_metrics, #22198)."""
    quality_metrics = {
        "analysis_timestamp": cached_analysis.get("timestamp"),
        "codebase_metrics": cached_analysis.get("codebase_metrics", {}),
        "quality_indicators": {},
        "recommendations": [],
    }

    # Process code analysis results if available
    if "code_analysis" in cached_analysis:
        code_data = cached_analysis["code_analysis"]

        quality_metrics["quality_indicators"] = {
            "complexity_score": code_data.get("complexity", 0),
            "maintainability": code_data.get("maintainability", "unknown"),
            "test_coverage": code_data.get("test_coverage", 0),
            "documentation_coverage": code_data.get("doc_coverage", 0),
        }

        quality_metrics["recommendations"].extend(quality_recommendations(code_data))

    return quality_metrics


@router.get("/code/quality-metrics", response_model=AnalyticsCodeQualityMetricsResponse, dependencies=SOURCE_SCOPED)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_code_quality_metrics",
    error_code_prefix="ANALYTICS_CODE",
)
async def get_code_quality_metrics(
    source_id: SourceIdQuery,
    admin_check: bool = Depends(check_admin_permission),
):
    """
    Get code quality metrics from cached analysis

    Issue #744: Requires admin authentication.
    """
    cached_analysis = get_cached_analysis(analytics_state, source_id)

    if not cached_analysis:
        return {
            "status": "no_analysis_available",
            "message": "No cached code analysis found. Run /code/index first.",
            "suggestion": "POST /api/analytics/code/index with analysis_type='full'",
        }

    return _build_quality_metrics(cached_analysis)


def _build_chain_correlation(static_endpoints: list, runtime_patterns: dict) -> dict:
    """Helper for get_communication_chains. Ref: #1088."""
    correlation = {}
    for endpoint in static_endpoints:
        if endpoint in runtime_patterns:
            response_times = analytics_controller.response_times[endpoint]
            correlation[endpoint] = {
                "static_detected": True,
                "runtime_calls": runtime_patterns[endpoint],
                "avg_response_time": (sum(response_times) / len(response_times) if response_times else 0),
            }
    return correlation


def _build_chain_insights(static_endpoints: list, runtime_patterns: dict) -> list:
    """Helper for get_communication_chains. Ref: #1088."""
    insights = []
    unused = [ep for ep in static_endpoints if ep not in runtime_patterns]
    if unused:
        insights.append(
            {
                "type": "unused_endpoints",
                "message": (f"Found {len(unused)} endpoints that are defined but not used"),
                "details": unused[:5],
            }
        )
    runtime_only = [ep for ep in runtime_patterns if ep not in static_endpoints]
    if runtime_only:
        insights.append(
            {
                "type": "undocumented_endpoints",
                "message": (f"Found {len(runtime_only)} endpoints in use but not in static analysis"),
                "details": runtime_only[:5],
            }
        )
    return insights


@router.get(
    "/code/communication-chains",
    response_model=AnalyticsCodeCommunicationChainsResponse,
    dependencies=SOURCE_SCOPED,
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_communication_chains",
    error_code_prefix="ANALYTICS_CODE",
)
async def get_communication_chains(
    source_id: SourceIdQuery,
    admin_check: bool = Depends(check_admin_permission),
):
    """
    Get communication chain analysis from code analysis

    Issue #744: Requires admin authentication.
    """
    cached_analysis = get_cached_analysis(analytics_state, source_id)

    if not cached_analysis or "communication_chains" not in cached_analysis:
        return {
            "status": "no_analysis_available",
            "message": "No communication chain analysis found.",
            "suggestion": ("POST /api/analytics/code/index with analysis_type='communication_chains'"),
        }

    chains = cached_analysis["communication_chains"]
    static_endpoints = chains.get("api_endpoints", [])
    runtime_patterns = analytics_controller.api_frequencies

    enhanced_chains = {
        "static_analysis": chains,
        "runtime_patterns": dict(analytics_controller.communication_chains),
        "correlation_analysis": _build_chain_correlation(static_endpoints, runtime_patterns),
        "insights": _build_chain_insights(static_endpoints, runtime_patterns),
    }

    return enhanced_chains


def _build_endpoint_correlation_data(
    static_patterns: dict,
    runtime_patterns: dict,
) -> dict:
    """
    Build correlation data for each endpoint from static and runtime patterns.

    Issue #620: Extracted from analyze_communication_chains_detailed.

    Args:
        static_patterns: Static analysis patterns
        runtime_patterns: Runtime API frequency patterns

    Returns:
        Dict mapping endpoints to correlation data
    """
    correlation_data = {}
    for endpoint in static_patterns.get("api_endpoints", []):
        response_times = analytics_controller.response_times.get(endpoint, [])
        runtime_calls = runtime_patterns.get(endpoint, 0)

        correlation_data[endpoint] = {
            "static_detected": True,
            "runtime_calls": runtime_calls,
            "avg_response_time": sum(response_times) / max(len(response_times), 1),
            "error_rate": (analytics_controller.error_counts.get(endpoint, 0) / max(runtime_calls, 1) * 100),
        }
    return correlation_data


def _unused_endpoints_insight(static_patterns: dict, runtime_patterns: dict) -> list:
    """Insight for static endpoints never seen at runtime (split from the insights builder, #22198)."""
    unused_endpoints = [ep for ep in static_patterns.get("api_endpoints", []) if ep not in runtime_patterns]
    if not unused_endpoints:
        return []
    return [
        {
            "type": "unused_endpoints",
            "count": len(unused_endpoints),
            "endpoints": unused_endpoints[:10],
            "recommendation": "Consider removing unused endpoints or adding tests",
        }
    ]


def _high_error_endpoints_insight(correlation_data: dict) -> list:
    """Insight for endpoints with an error rate above 5% (split from the insights builder, #22198)."""
    high_error_endpoints = [ep for ep, data in correlation_data.items() if data["error_rate"] > 5.0]
    if not high_error_endpoints:
        return []
    return [
        {
            "type": "high_error_endpoints",
            "count": len(high_error_endpoints),
            "endpoints": high_error_endpoints,
            "recommendation": "Investigate and fix endpoints with high error rates",
        }
    ]


def _generate_communication_chain_insights(
    static_patterns: dict,
    runtime_patterns: dict,
    correlation_data: dict,
) -> list:
    """
    Generate insights from communication chain analysis.

    Issue #620: Extracted from analyze_communication_chains_detailed.

    Args:
        static_patterns: Static analysis patterns
        runtime_patterns: Runtime API frequency patterns
        correlation_data: Endpoint correlation data

    Returns:
        List of insight dictionaries
    """
    insights = []
    insights.extend(_unused_endpoints_insight(static_patterns, runtime_patterns))
    insights.extend(_high_error_endpoints_insight(correlation_data))
    return insights


@router.post(
    "/code/analyze/communication-chains",
    response_model=AnalyticsCodeCommunicationChainsResponse,
    dependencies=SOURCE_SCOPED,
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="analyze_communication_chains_detailed",
    error_code_prefix="ANALYTICS_CODE",
)
async def analyze_communication_chains_detailed(
    source_id: SourceIdQuery,
    admin_check: bool = Depends(check_admin_permission),
):
    """
    Perform detailed communication chain analysis.

    Issue #744: Requires admin authentication.
    Issue #620: Refactored to use extracted helper methods.
    """
    root = await resolve_scan_root(require_source_id(source_id, "communication-chain analysis"))
    results = await run_source_analysis(analytics_controller, source_id, root, "communication_chains")

    # Enhance with runtime correlation
    if results.get("status") == "success":
        runtime_patterns = analytics_controller.api_frequencies
        static_patterns = results.get("communication_chains", {})

        # Build correlation data (Issue #620: uses helper)
        correlation_data = _build_endpoint_correlation_data(static_patterns, runtime_patterns)
        results["runtime_correlation"] = correlation_data

        # Generate insights (Issue #620: uses helper)
        results["insights"] = _generate_communication_chain_insights(
            static_patterns, runtime_patterns, correlation_data
        )

    return results


def _security_issue_count(source_id: str) -> int | None:
    """Count the source's security problems in ChromaDB; None when no collection exists (#22198)."""
    from api.codebase_analytics.storage import get_code_collection

    code_collection = get_code_collection(source_id)
    if not code_collection:
        return None
    pages = iter_collection_pages_sync(
        code_collection.get,
        page_size=METADATA_PAGE_SIZE,
        where=security_problem_filter(source_id),
        include=["metadatas"],
    )
    return sum(len(page.get("metadatas") or []) for page in pages)


def _calculate_security_score(cached_analysis: dict, source_id: str) -> float:
    """
    Calculate security score from ChromaDB problems (Issue #665: extracted).

    Issue #543: Calculate security score from actual problems.

    Only ONE source's problems count (#22198): the read carries the source_id filter.

    Args:
        cached_analysis: Cached code analysis data
        source_id: The code source whose problems are scored

    Returns:
        Security score (0-100)
    """
    try:
        security_issue_count = _security_issue_count(source_id)
        if security_issue_count is None:
            return 0.0  # No data available

        total_files = cached_analysis.get("codebase_metrics", {}).get("total_files", 100)

        # Score: 100 - (issues per file * 100), min 0
        if total_files > 0:
            return round(max(0, 100 - (security_issue_count / total_files * 100)), 1)
        return 0.0  # No files analyzed

    except Exception as e:
        logger.warning("Failed to calculate security score: %s", e)
        return 0.0  # Unknown when can't calculate


def _code_data_factors(code_data: dict) -> dict:
    """The four quality factors read straight from code_analysis (split from _calculate_quality_factors, #22198)."""
    # Complexity score (inverted - lower complexity is better)
    complexity = code_data.get("complexity", 10)
    # Maintainability (convert to numeric)
    maintainability = code_data.get("maintainability", "poor")
    return {
        "complexity": max(0, (10 - complexity) * 10),
        "test_coverage": code_data.get("test_coverage", 0),
        "documentation": code_data.get("doc_coverage", 0),
        "maintainability": MAINTAINABILITY_SCORES.get(maintainability, 40),
    }


def _calculate_quality_factors(cached_analysis: dict, source_id: str) -> dict:
    """
    Calculate quality factors from cached analysis (Issue #665: extracted).

    Args:
        cached_analysis: Cached code analysis data
        source_id: The code source the security factor is scoped to

    Returns:
        Dict of quality factor scores
    """
    quality_factors = {
        "complexity": 0,
        "maintainability": 0,
        "test_coverage": 0,
        "documentation": 0,
        "security": 0,
    }

    if "code_analysis" not in cached_analysis:
        return quality_factors

    quality_factors.update(_code_data_factors(cached_analysis["code_analysis"]))

    # Security score
    quality_factors["security"] = _calculate_security_score(cached_analysis, source_id)

    return quality_factors


async def _cached_or_fresh_analysis(source_id: str) -> dict:
    """The source's cached analysis, else a scan of THIS source's checkout cached under it only (#22363)."""
    # A source with no checkout is a 404, as the debt routes answer (#22198).
    root = await resolve_scan_root(require_source_id(source_id, "quality-score request"))
    cached_analysis = get_cached_analysis(analytics_state, source_id)
    if not cached_analysis:
        cached_analysis = await run_source_analysis(analytics_controller, source_id, root, "full")
    return cached_analysis


@router.get(
    "/code/metrics/quality-score",
    response_model=AnalyticsCodeQualityScoreResponse,
    dependencies=SOURCE_SCOPED,
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_code_quality_score",
    error_code_prefix="ANALYTICS_CODE",
)
async def get_code_quality_score(
    source_id: SourceIdQuery,
    admin_check: bool = Depends(check_admin_permission),
):
    """
    Get comprehensive code quality score.

    Issue #665: Refactored with extracted helper functions.
    Issue #744: Requires admin authentication.
    """
    cached_analysis = await _cached_or_fresh_analysis(source_id)

    # Calculate quality factors (Issue #665: uses helper)
    # In a thread: the security factor reads the code collection.
    quality_factors = await asyncio.to_thread(_calculate_quality_factors, cached_analysis, source_id)

    # Calculate overall score
    overall_score = sum(quality_factors.values()) / len(quality_factors)

    return {
        "overall_score": round(overall_score, 1),
        "grade": get_grade_from_score(overall_score),
        "quality_factors": quality_factors,
        "recommendations": [],
        "last_analysis": cached_analysis.get("timestamp"),
        "codebase_metrics": cached_analysis.get("codebase_metrics", {}),
    }
