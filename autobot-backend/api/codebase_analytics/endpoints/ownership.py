# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Code Ownership and Expertise endpoints (Issue #248)

Provides:
- Code ownership analysis per file/directory
- Expertise scoring by contributor
- Knowledge gap detection
- Team coverage metrics
"""

import asyncio
import sys
from pathlib import Path

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from api.analytics_shared import require_source_git_root
from api.source_scope import SourceIdQuery, require_source_id
from autobot_shared.error_boundaries import ROUTE_DEADLINE_GRACE, ErrorCategory, bounded, with_error_handling
from autobot_shared.logging_manager import get_logger
from utils.last_analysis_results import AnalysisSection, names_whole_root, remember_result

logger = get_logger(__name__)

router = APIRouter(prefix="/ownership", tags=["ownership"])

# Cache for ownership analysis (in-memory, refreshed on demand)
# Keyed by source_id (or "") to prevent cross-project leakage (#3685)
_ownership_analysis_cache: dict[str, dict] = {}
_ownership_analysis_cache_lock = asyncio.Lock()


def _get_ownership_analyzer():
    """
    Get OwnershipAnalyzer instance.

    Lazy import to avoid circular dependencies and allow graceful degradation
    if the tools module is not available.
    """
    try:
        import importlib.util

        # Add backend root so ownership_analyzer.py can import from utils
        backend_root = str(Path(__file__).resolve().parents[3])
        if backend_root not in sys.path:
            sys.path.insert(0, backend_root)

        # Load ownership_analyzer from code_analysis/src/ (#1210)
        analyzer_path = Path(__file__).resolve().parents[3] / "code_analysis" / "src" / "ownership_analyzer.py"

        if not analyzer_path.exists():
            logger.warning("OwnershipAnalyzer not available: %s does not exist", analyzer_path)
            return None

        spec = importlib.util.spec_from_file_location("ownership_analyzer", analyzer_path)
        if spec is None or spec.loader is None:
            logger.warning("OwnershipAnalyzer not available: Could not load spec")
            return None

        analyzer_module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(analyzer_module)

        return analyzer_module.OwnershipAnalyzer()
    except Exception as e:
        logger.warning("OwnershipAnalyzer not available: %s", e)
        return None


def _escapes_root(path: str, project_root: str) -> bool:
    """True only when ``path`` climbs OUT of ``project_root`` after normalising.

    #13602: distinguishes a genuine traversal attempt ("../../etc/passwd") from
    a request scoped to a different, legitimate root. Both were logged as
    attacks, so ordinary use filled the security log with false alerts.
    """
    from pathlib import Path as _Path

    try:
        resolved = _Path(path).resolve()
        root = _Path(project_root).resolve()
    except (OSError, ValueError):
        return True
    if resolved == root or root in resolved.parents:
        return False
    # Inside the root before normalising but outside after => it climbed out.
    return ".." in _Path(path).parts


def _validate_path_security(path: str, project_root: str) -> JSONResponse | None:
    """
    Validate that path is within project root.

    Uses shared path validator (#1721).

    Returns:
        JSONResponse error if validation fails, None if valid
    """
    from autobot_shared.security.path_validator import validate_source_path

    try:
        validate_source_path(path, project_root, opened_as_sent=True)
        return None
    except ValueError:
        # #13602: this fired on every legitimate source-scoped request and read
        # as an attack, which devalues the real ones — and it echoed the
        # internal clone path into the log. A path that stays inside its root
        # after normalisation is a scope mismatch, not an escape attempt; only
        # a path that climbs out of it is worth an attack-shaped warning.
        if _escapes_root(path, project_root):
            # The requested path is the attacker-supplied string and the only
            # forensically useful field; the root is ours and stays out of the
            # log. The first version of this logged exactly the wrong one.
            # %r, truncated: the attacker controls this string, and an
            # unescaped newline in it forges log lines.
            logger.warning("Path traversal attempt blocked: %r", str(path)[:200])
        else:
            # Still WARNING, deliberately: an alert keyed on a rejected path must
            # keep firing. Only the misleading "attack" wording is scoped to an
            # actual climb out of the root.
            logger.warning("Rejected a path outside the resolved scan root for this source")
        return JSONResponse(
            {
                "status": "error",
                "message": "Invalid path: must be within project root",
                "summary": {},
                "file_ownership": [],
                "directory_ownership": [],
                "expertise_scores": [],
                "knowledge_gaps": [],
                "metrics": {},
            },
            status_code=400,
        )


# #14015: module level so the route decorator can clear it. A route bound
# BELOW its own internal budget converts a slow success into a guaranteed 504.
ANALYSIS_TIMEOUT = 180  # 3 minute timeout for git operations


async def _run_ownership_analysis(analyzer, path: str, pattern_list: list, days: int):
    """
    Run ownership analysis with timeout.

    Args:
        analyzer: OwnershipAnalyzer instance
        path: Path to analyze
        pattern_list: List of glob patterns
        days: Days for recency scoring

    Returns:
        Analysis result or None if timed out
    """
    try:
        coro = analyzer.analyze_ownership(path, pattern_list, days)
        if asyncio.iscoroutine(coro):
            return await asyncio.wait_for(coro, timeout=ANALYSIS_TIMEOUT)
        else:
            return await asyncio.wait_for(
                asyncio.get_running_loop().run_in_executor(None, lambda: coro),
                timeout=ANALYSIS_TIMEOUT,
            )
    except asyncio.TimeoutError:
        logger.warning("Ownership analysis timed out after %d seconds", ANALYSIS_TIMEOUT)
        return None


def _build_ownership_result(analysis: dict, path: str) -> dict:
    """Build success result from analysis data with limits on list sizes."""
    return {
        "status": "success",
        "path": path,
        "analysis_time_seconds": analysis.get("analysis_time_seconds", 0),
        "summary": analysis.get("summary", {}),
        "file_ownership": analysis.get("file_ownership", [])[:50],
        "directory_ownership": analysis.get("directory_ownership", [])[:30],
        "expertise_scores": analysis.get("expertise_scores", [])[:20],
        "knowledge_gaps": analysis.get("knowledge_gaps", [])[:30],
        "metrics": analysis.get("metrics", {}),
        "storage_type": "live_analysis",
    }


def _build_ownership_error_response(message: str, include_lists: bool = True) -> dict:
    """Build error response for ownership analysis.

    Issue #665: Extracted from get_ownership_analysis to reduce function length.

    Args:
        message: Error message to include
        include_lists: Whether to include empty list fields

    Returns:
        Error response dictionary
    """
    response = {
        "status": "error",
        "message": message,
        "summary": {},
    }
    if include_lists:
        response.update(
            {
                "file_ownership": [],
                "directory_ownership": [],
                "expertise_scores": [],
                "knowledge_gaps": [],
                "metrics": {},
            }
        )
    return response


def _build_expertise_response(scores: list, total: int, source: str, status: str = "success") -> dict:
    """Build response for expertise scores endpoint.

    Issue #665: Extracted from get_expertise_scores to reduce function length.

    Args:
        scores: List of expertise scores
        total: Total number of scores
        source: Data source (cache or live_analysis)
        status: Response status

    Returns:
        Response dictionary
    """
    return {
        "status": status,
        "expertise_scores": scores,
        "total": total,
        "source": source,
    }


def _build_expertise_error(message: str) -> dict:
    """Build error response for expertise scores endpoint.

    Issue #665: Extracted from get_expertise_scores to reduce function length.

    Args:
        message: Error message

    Returns:
        Error response dictionary
    """
    return {
        "status": "error",
        "message": message,
        "expertise_scores": [],
        "total": 0,
    }


def _build_knowledge_gaps_response(gaps: list, total: int, source: str, status: str = "success") -> dict:
    """Build response for knowledge gaps endpoint.

    Issue #665: Extracted from get_knowledge_gaps to reduce function length.

    Args:
        gaps: List of knowledge gaps
        total: Total number of gaps
        source: Data source (cache or live_analysis)
        status: Response status

    Returns:
        Response dictionary
    """
    return {
        "status": status,
        "knowledge_gaps": gaps,
        "total": total,
        "source": source,
    }


def _build_knowledge_gaps_error(message: str) -> dict:
    """Build error response for knowledge gaps endpoint.

    Issue #665: Extracted from get_knowledge_gaps to reduce function length.

    Args:
        message: Error message

    Returns:
        Error response dictionary
    """
    return {
        "status": "error",
        "message": message,
        "knowledge_gaps": [],
        "total": 0,
    }


async def _check_ownership_cache(refresh: bool, source_id: str) -> JSONResponse | None:
    """Check cache for ownership analysis results.

    Issue #665: Extracted from get_ownership_analysis to reduce function length.
    Issue #3685: Keyed by source_id to prevent cross-project cache leakage.
    """
    async with _ownership_analysis_cache_lock:
        cached = _ownership_analysis_cache.get(require_source_id(source_id, "ownership cache key"))
        if cached and not refresh:
            logger.info(
                "Returning cached ownership analysis (%d files)",
                cached.get("summary", {}).get("total_files", 0),
            )
            return JSONResponse({**cached, "source_id": source_id})
    return None


async def _cache_ownership_result(result: dict, source_id: str) -> None:
    """Cache ownership analysis result.

    Issue #665: Extracted from get_ownership_analysis to reduce function length.
    Issue #3685: Keyed by source_id to prevent cross-project cache leakage.
    """
    async with _ownership_analysis_cache_lock:
        _ownership_analysis_cache[require_source_id(source_id, "ownership cache key")] = result


@router.get("/analysis")
@bounded(ANALYSIS_TIMEOUT + ROUTE_DEADLINE_GRACE)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_ownership_analysis",
    error_code_prefix="CODEBASE",
)
async def get_ownership_analysis(
    source_id: SourceIdQuery,
    path: str = Query(None, description="Root path to analyze"),
    refresh: bool = Query(False, description="Force fresh analysis"),
    patterns: str = Query("**/*.py,**/*.ts,**/*.vue", description="Glob patterns"),
    days: int = Query(90, description="Days for recency scoring"),
):
    """Analyze code ownership (Issue #248). Issue #665: Refactored with helpers."""
    # Resolve the source first: a source without a checkout is a 404 even when a result is cached.
    scan_root = str(await require_source_git_root(source_id))
    cached = await _check_ownership_cache(refresh, source_id=source_id)
    if cached:
        return cached

    # #13602: was the project root on the next-but-one line, discarding the
    # clone path resolved just above. A source's clone path lives under
    # data/code-sources/<id> while the project root resolves to the checkout —
    # sibling subtrees that never nest, so the containment check rejected EVERY
    # source-scoped request. Deterministic, not layout-dependent.
    # Now uses the canonical resolver (#12330), as environment.py, call_graph.py
    # and dependencies.py already do, instead of hand-rolling the lookup.
    if not path:
        path = scan_root

    error_response = _validate_path_security(path, scan_root)
    if error_response:
        return error_response

    pattern_list = [p.strip() for p in patterns.split(",")]

    try:
        analyzer = _get_ownership_analyzer()
        if not analyzer:
            return JSONResponse(
                _build_ownership_error_response("OwnershipAnalyzer not available. Check tools installation.")
            )

        analysis = await _run_ownership_analysis(analyzer, path, pattern_list, days)
        if analysis is None:
            return JSONResponse(
                {
                    "status": "partial",
                    "message": f"Analysis timed out after {ANALYSIS_TIMEOUT}s. Try with fewer patterns.",
                    "summary": {},
                }
            )

        result = _build_ownership_result(analysis, path)
        await _cache_ownership_result(result, source_id=source_id)
        if days == 90 and patterns == "**/*.py,**/*.ts,**/*.vue" and await names_whole_root(path, scan_root):
            await remember_result(AnalysisSection.OWNERSHIP, source_id, {**result, "source_id": source_id})

        logger.info(
            "Ownership analysis complete: %d files, %d gaps",
            result["summary"].get("total_files", 0),
            result["summary"].get("knowledge_gaps_count", 0),
        )
        return JSONResponse({**result, "source_id": source_id})

    except Exception as e:
        logger.error("Ownership analysis failed: %s", e, exc_info=True)
        return JSONResponse(_build_ownership_error_response("Ownership analysis failed", include_lists=False))


@router.get("/expertise")
@bounded(ANALYSIS_TIMEOUT + ROUTE_DEADLINE_GRACE)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_expertise_scores",
    error_code_prefix="CODEBASE",
)
async def get_expertise_scores(
    source_id: SourceIdQuery,
    path: str = Query(None, description="Root path to analyze"),
):
    """
    Get contributor expertise scores for a codebase (Issue #248).
    Issue #665: Refactored to use extracted helpers for response building.

    Returns expertise rankings based on:
    - Lines of code authored
    - Commit frequency
    - Recency of contributions
    - Number of files/directories owned
    """
    # Resolve first, as /analysis does: a rejected checkout is a 400 even when a result is cached (#20513)
    scan_root = str(await require_source_git_root(source_id))
    # Check cache first - Issue #3685: Scoped by source_id
    async with _ownership_analysis_cache_lock:
        cached = _ownership_analysis_cache.get(require_source_id(source_id, "ownership cache key"))
        if cached and cached.get("expertise_scores"):
            scores = cached["expertise_scores"]
            return JSONResponse({**_build_expertise_response(scores, len(scores), "cache"), "source_id": source_id})

    # Run fresh analysis if no cache
    if not path:
        path = scan_root

    # Security: Validate path is within the resolved scan root
    error_response = _validate_path_security(path, scan_root)
    if error_response:
        return error_response

    try:
        analyzer = _get_ownership_analyzer()
        if not analyzer:
            return JSONResponse(_build_expertise_error("OwnershipAnalyzer not available"))

        analysis = await analyzer.analyze_ownership(path)
        expertise_scores = analysis.get("expertise_scores", [])

        return JSONResponse(
            {
                **_build_expertise_response(expertise_scores[:20], len(expertise_scores), "live_analysis"),
                "source_id": source_id,
            }
        )

    except Exception as e:
        logger.error("Failed to get expertise scores: %s", e, exc_info=True)
        return JSONResponse(_build_expertise_error("Internal server error"))


@router.get("/knowledge-gaps")
@bounded(ANALYSIS_TIMEOUT + ROUTE_DEADLINE_GRACE)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_knowledge_gaps",
    error_code_prefix="CODEBASE",
)
async def get_knowledge_gaps(
    source_id: SourceIdQuery,
    path: str = Query(None, description="Root path to analyze"),
    risk_level: str = Query(None, description="Filter by risk level (critical, high, medium, low)"),
):
    """
    Get knowledge gaps in the codebase (Issue #248).
    Issue #665: Refactored to use extracted helpers for response building.

    Detects areas with:
    - Single contributor (bus factor = 1)
    - Inactive maintainers
    - High ownership concentration
    """
    # Resolve first, as /analysis does: a rejected checkout is a 400 even when a result is cached (#20513)
    scan_root = str(await require_source_git_root(source_id))
    # Check cache first - Issue #3685: Scoped by source_id
    async with _ownership_analysis_cache_lock:
        cached = _ownership_analysis_cache.get(require_source_id(source_id, "ownership cache key"))
        if cached and cached.get("knowledge_gaps"):
            gaps = cached["knowledge_gaps"]
            if risk_level:
                gaps = [g for g in gaps if g.get("risk_level") == risk_level]
            return JSONResponse({**_build_knowledge_gaps_response(gaps, len(gaps), "cache"), "source_id": source_id})

    # Run fresh analysis if no cache
    if not path:
        path = scan_root

    # Security: Validate path is within the resolved scan root
    error_response = _validate_path_security(path, scan_root)
    if error_response:
        return error_response

    try:
        analyzer = _get_ownership_analyzer()
        if not analyzer:
            return JSONResponse(_build_knowledge_gaps_error("OwnershipAnalyzer not available"))

        analysis = await analyzer.analyze_ownership(path)
        gaps = analysis.get("knowledge_gaps", [])

        if risk_level:
            gaps = [g for g in gaps if g.get("risk_level") == risk_level]

        return JSONResponse(
            {**_build_knowledge_gaps_response(gaps[:30], len(gaps), "live_analysis"), "source_id": source_id}
        )

    except Exception as e:
        logger.error("Failed to get knowledge gaps: %s", e, exc_info=True)
        return JSONResponse(_build_knowledge_gaps_error("Internal server error"))
