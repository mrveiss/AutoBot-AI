# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Bug Prediction System API (Issue #224)

Uses historical bug data, code patterns, and risk factors to predict
where bugs are likely to occur. Provides risk scoring, prevention tips,
and targeted testing suggestions.
"""

import asyncio
import json
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, Query

from api.analytics_bug_prediction_cache import get_cached_prediction, set_cached_prediction
from api.analytics_bug_prediction_coverage import (
    CODE_FILE_SET,
    comparable_history,
    coverage,
    find_files,
    no_files_message,
    prediction_snapshot,
    trend_data_points,
)
from api.analytics_bug_prediction_scope import (
    file_in_source,
    scan_root,
    scoped_key,
    source_relative_path,
    validate_include_pattern,
)
from api.analytics_shared import no_data_response
from api.codebase_analytics.endpoints.shared import require_source_access
from api.codebase_analytics.task_routes import add_clear_stuck_route
from api.schemas_analytics import (
    BugPredictionAnalysisResponse,
    BugPredictionAnalyzeResponse,
    BugPredictionCachedResponse,
    BugPredictionClearStuckResponse,
    BugPredictionFileResponse,
    BugPredictionHeatmapResponse,
    BugPredictionHighRiskResponse,
    BugPredictionRecordBugResponse,
    BugPredictionRiskFactorsResponse,
    BugPredictionStatusResponse,
    BugPredictionSummaryResponse,
    BugPredictionTrendsResponse,
    BugRiskFactor,
    RiskLevel,
)
from api.source_scope import SourceIdQuery, cached_task_result, predates_last_sync, source_scoped_prefix
from auth_middleware import check_admin_permission
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.git_probe import start_git
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_redis_client
from autobot_shared.status_enums import Severity
from autobot_shared.subprocess_reap import kill_and_reap
from code_intelligence.shared.scoring import get_bug_risk_level, get_bug_risk_recommendation
from constants.threshold_constants import TimingConstants
from tasks.analytics_tasks import run_bug_prediction_analysis
from utils.celery_task_status import get_latest_task_result, known_task_status_or_404, store_latest_task_id
from utils.io_executor import run_in_analytics_executor
from utils.last_analysis_results import AnalysisSection

logger = get_logger(__name__)

router = APIRouter(
    prefix="/bug-prediction",
    tags=["bug-prediction", "analytics"],
    dependencies=[Depends(validate_include_pattern)],
)

# Per-source authorization goes on the source-scoped routes only: /status, /factors and /tasks/clear-stuck
# take no source, and the router-level form changed what an internal key gets there (401, not 403).
_SOURCE_ACCESS = [Depends(require_source_access)]

_REDIS_PREFIX = "bug_pred_task:"
_BATCH_SIZE = 50

# Performance optimization: O(1) lookup for control flow keywords (Issue #326)
CONTROL_FLOW_KEYWORDS = {"if ", "elif ", "else:", "try:", "except:", "for ", "while "}

_FUNCTION_DEF_PREFIXES = ("def ", "async def ")  # Issue #380


def _build_file_risk_dict(
    file_path: str,
    risk_score: float,
    factors: dict[str, float],
    bug_count_history: int = 0,
) -> dict[str, Any]:
    """
    Build a file risk analysis dict with standardized structure.

    Issue #281: Extracted helper to reduce repetition in predict_bug_risk_for_codebase.

    Args:
        file_path: Relative path to the file
        risk_score: Calculated risk score (0-100)
        factors: Dict of risk factor values
        bug_count_history: Historical bug count for file

    Returns:
        Dict with risk assessment for the file
    """
    return {
        "file_path": file_path,
        "risk_score": round(risk_score, 1),
        "risk_level": get_bug_risk_level(risk_score).value,
        "factors": factors,
        "bug_count_history": bug_count_history,
        "prevention_tips": get_prevention_tips(factors),
        "suggested_tests": get_suggested_tests(file_path, factors),
    }


# ============================================================================
# Models
# ============================================================================


# ============================================================================
# Risk Weights Configuration
# ============================================================================


RISK_WEIGHTS = {
    BugRiskFactor.COMPLEXITY: 0.20,
    BugRiskFactor.CHANGE_FREQUENCY: 0.20,
    BugRiskFactor.BUG_HISTORY: 0.25,
    BugRiskFactor.TEST_COVERAGE: 0.15,
    BugRiskFactor.CODE_AGE: 0.05,
    BugRiskFactor.AUTHOR_EXPERIENCE: 0.05,
    BugRiskFactor.FILE_SIZE: 0.05,
    BugRiskFactor.DEPENDENCY_COUNT: 0.05,
}


PREVENTION_TIPS = {
    BugRiskFactor.COMPLEXITY: [
        "Break down complex functions into smaller, testable units",
        "Add inline comments explaining complex logic",
        "Consider extracting helper functions",
        "Use design patterns to reduce cyclomatic complexity",
    ],
    BugRiskFactor.CHANGE_FREQUENCY: [
        "Stabilize the module before adding new features",
        "Review recent changes thoroughly",
        "Add regression tests for frequently changed code",
        "Consider refactoring to reduce change coupling",
    ],
    BugRiskFactor.BUG_HISTORY: [
        "Review all bug fix commits in this file",
        "Add defensive programming patterns",
        "Increase test coverage significantly",
        "Consider a comprehensive code review",
    ],
    BugRiskFactor.TEST_COVERAGE: [
        "Add unit tests for untested functions",
        "Create integration tests for critical paths",
        "Add edge case tests",
        "Consider mutation testing to improve test quality",
    ],
    BugRiskFactor.FILE_SIZE: [
        "Split large file into smaller modules",
        "Extract reusable components",
        "Apply single responsibility principle",
    ],
    BugRiskFactor.DEPENDENCY_COUNT: [
        "Reduce coupling by using dependency injection",
        "Consider facade pattern to simplify dependencies",
        "Review if all dependencies are necessary",
    ],
}


# ============================================================================
# Utility Functions
# ============================================================================


def get_prevention_tips(factors: dict[str, float]) -> list[str]:
    """Get prevention tips based on highest risk factors."""
    tips = []
    sorted_factors = sorted(factors.items(), key=lambda x: x[1], reverse=True)

    for factor_name, score in sorted_factors[:3]:
        if score > 50:
            try:
                factor = BugRiskFactor(factor_name)
                tips.extend(PREVENTION_TIPS.get(factor, [])[:2])
            except ValueError:
                continue

    return tips[:5]


def get_suggested_tests(file_path: str, factors: dict[str, float]) -> list[str]:
    """Generate suggested tests based on risk factors."""
    suggestions = []
    basename = Path(file_path).stem

    if factors.get("complexity", 0) > 50:
        suggestions.append(f"Add boundary condition tests for {basename}")
        suggestions.append(f"Test error handling paths in {basename}")

    if factors.get("change_frequency", 0) > 50:
        suggestions.append(f"Add regression tests for recent changes in {basename}")

    if factors.get("bug_history", 0) > 50:
        suggestions.append(f"Create tests covering previous bug scenarios in {basename}")

    if factors.get("test_coverage", 0) > 50:  # High means low coverage
        suggestions.append(f"Increase unit test coverage for {basename}")
        suggestions.append(f"Add integration tests for {basename}")

    return suggestions[:4]


async def _git_file_counts(root: Path, what: str, *log_args: str) -> dict[str, int] | None:
    """How many of the commits that ``git log <log_args>`` selects name each file, in the clone at ``root``.

    ``{}`` when git refuses, as it does for a source without a repository. ``None`` when it did not finish:
    the counts are unknown, not zero.
    """
    try:
        # quotepath off: a name outside ASCII is printed as it is, so it matches the file on disk.
        proc = await start_git(
            "-c", "core.quotepath=off", "log", *log_args, "--name-only", "--pretty=format:", cwd=root
        )

        try:
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=TimingConstants.SHORT_TIMEOUT)
        except asyncio.TimeoutError:
            await kill_and_reap(proc, bounded=True)
            logger.warning("Git %s command timed out", what)
            return None

        if proc.returncode != 0:
            return {}

        return dict(Counter(line for line in stdout.decode("utf-8", errors="replace").split("\n") if line))

    except Exception as e:
        logger.warning("Failed to get git %s: %s", what, e)
        return None


async def get_git_bug_history(root: Path) -> dict[str, int] | None:
    """Per file, the commits of the last year whose message names a fix, bug, error or issue (#18030)."""
    words = ("--grep=fix", "--grep=bug", "--grep=error", "--grep=issue")
    return await _git_file_counts(root, "bug history", "--since=1 year ago", "--regexp-ignore-case", *words)


async def get_file_change_frequency(root: Path) -> dict[str, int] | None:
    """Get change frequency for files in the last 90 days, in the clone at ``root``."""
    return await _git_file_counts(root, "change frequency", "--since=90 days ago")


def _score_from_thresholds(
    value: float,
    thresholds: list[tuple[float, int]],
) -> int:
    """
    Calculate score based on threshold levels.

    Issue #281: Extracted helper to reduce repetition in analyze_file_complexity.
    Each threshold is (min_value, score_to_add) - checked in order, first match wins.

    Args:
        value: The metric value to evaluate
        thresholds: List of (threshold, score) tuples, checked in order

    Returns:
        Score for the first matching threshold, or 0 if none match
    """
    for threshold, score in thresholds:
        if value > threshold:
            return score
    return 0


def _calculate_max_indent(lines: list) -> int:
    """Calculate max indentation depth (Issue #398: extracted)."""
    max_indent = 0
    for line in lines:
        if line.strip():
            indent = len(line) - len(line.lstrip())
            spaces = indent // 4 if "    " in line[:indent] else indent // 2
            max_indent = max(max_indent, spaces)
    return max_indent


def _calculate_conditional_density(lines: list, line_count: int) -> float:
    """Calculate conditional statement density (Issue #398: extracted)."""
    conditionals = sum(1 for line in lines if any(kw in line for kw in CONTROL_FLOW_KEYWORDS))
    return conditionals / max(line_count, 1) * 100


def _calculate_complexity_score(lines: list) -> int:
    """Calculate total complexity score from code lines (Issue #398: extracted)."""
    line_count = len(lines)
    score = _score_from_thresholds(line_count, [(500, 30), (300, 20), (100, 10)])
    score += _score_from_thresholds(_calculate_max_indent(lines), [(6, 25), (4, 15), (2, 5)])
    score += _score_from_thresholds(_calculate_conditional_density(lines, line_count), [(15, 25), (10, 15), (5, 5)])
    func_count = sum(1 for line in lines if line.strip().startswith(_FUNCTION_DEF_PREFIXES))
    score += _score_from_thresholds(func_count, [(20, 20), (10, 10)])
    return min(100, score)


def _complexity_of(path: Path) -> float:
    """File complexity 0-100; blocking, so run it in a worker thread."""
    try:
        if not path.exists():
            return 30
        content = path.read_text(encoding="utf-8", errors="ignore")
        return _calculate_complexity_score(content.split("\n"))
    except Exception as e:
        logger.warning("Failed to analyze complexity for %s: %s", path, e)
        return 30


async def analyze_file_complexity(file_path: str) -> float:
    """Estimate file complexity 0-100 score (Issue #398: refactored)."""
    return await asyncio.to_thread(_complexity_of, Path(file_path))


# ============================================================================
# Prediction History Storage (Issue #569)
# ============================================================================

# Redis key for prediction history sorted set
_PREDICTION_HISTORY_KEY = "bug_prediction:history"
# Maximum history entries to retain (approx 1 year of daily predictions)
_MAX_HISTORY_ENTRIES = 400
# Trend direction threshold: changes within +/-5% are considered stable
_TREND_STABILITY_THRESHOLD_PCT = 5.0


def _calculate_avg_risk_score(analyzed_files: List[Dict[str, Any]]) -> float:
    """Helper for _store_prediction_history. Ref: #1088."""
    if not analyzed_files:
        return 0.0
    return sum(f.get("risk_score", 0) for f in analyzed_files) / len(analyzed_files)


async def _persist_prediction_to_redis(redis, key: str, snapshot: Dict[str, Any], timestamp_ms: int) -> None:
    """Helper for _store_prediction_history. Ref: #1088."""
    await asyncio.to_thread(
        redis.zadd,
        key,
        {json.dumps(snapshot): timestamp_ms},
    )
    await asyncio.to_thread(
        redis.zremrangebyrank,
        key,
        0,
        -(_MAX_HISTORY_ENTRIES + 1),
    )


async def _store_prediction_history(
    source_id: str,
    total_files: int,
    high_risk_count: int,
    risk_distribution: Dict[str, int],
    analyzed_files: List[Dict[str, Any]],
    file_set: str = CODE_FILE_SET,
    history_read: bool = True,
) -> bool:
    """
    Store a prediction snapshot for trend tracking.

    Issue #569: Stores prediction results in Redis sorted set for historical analysis.
    Each prediction includes timestamp, file counts, risk distribution, and average risk.

    Args:
        source_id: The source the snapshot belongs to (#18030)
        total_files: Number of matching files, analysed or not
        high_risk_count: Number of files with risk score >= 60
        risk_distribution: Dict mapping risk levels to file counts
        analyzed_files: List of analyzed file dicts with risk_score
        history_read: False when Git did not finish, so the scores lack its factors

    Returns:
        True if stored successfully, False otherwise
    """
    try:
        redis = get_redis_client(async_client=False, database="analytics")
        if not redis:
            logger.debug("Redis not available for prediction history storage")
            return False

        timestamp = datetime.now(tz=timezone.utc)
        timestamp_ms = int(timestamp.timestamp() * 1000)

        # Calculate average risk score and build snapshot
        avg_risk = _calculate_avg_risk_score(analyzed_files)
        snapshot = prediction_snapshot(
            timestamp, total_files, len(analyzed_files), high_risk_count, risk_distribution, avg_risk, file_set
        )
        snapshot["history_read"] = history_read

        # Persist to Redis sorted set and trim old entries
        await _persist_prediction_to_redis(
            redis, scoped_key(_PREDICTION_HISTORY_KEY, source_id), snapshot, timestamp_ms
        )

        logger.debug("Stored prediction history snapshot at %s", timestamp.isoformat())
        return True

    except Exception as e:
        logger.error("Failed to store prediction history: %s", e, exc_info=True)
        return False


async def _get_prediction_history(days: int, source_id: str) -> List[Dict[str, Any]]:
    """
    Retrieve prediction history for the specified time period.

    Issue #569: Fetches historical prediction data from Redis sorted set.

    Args:
        days: Number of days to look back

    Returns:
        List of prediction snapshots ordered by timestamp (oldest first)
    """
    try:
        redis = get_redis_client(async_client=False, database="analytics")
        if not redis:
            return []

        # Calculate time range
        end_time = datetime.now(tz=timezone.utc)
        start_time = end_time - timedelta(days=days)
        start_ms = int(start_time.timestamp() * 1000)
        end_ms = int(end_time.timestamp() * 1000)

        # Fetch entries within time range
        entries = await asyncio.to_thread(
            redis.zrangebyscore,
            scoped_key(_PREDICTION_HISTORY_KEY, source_id),
            start_ms,
            end_ms,
        )

        history = []
        for entry in entries:
            try:
                data = json.loads(entry)
                history.append(data)
            except json.JSONDecodeError:
                continue

        return history

    except Exception as e:
        logger.warning("Failed to retrieve prediction history: %s", e)
        return []


def _calculate_trend_direction(avg_risk_scores: List[float]) -> tuple:
    """Helper for _calculate_trend_metrics. Ref: #1088.

    Returns (trend_direction, risk_change_pct) by comparing first half to second half.
    """
    half = len(avg_risk_scores) // 2
    if half == 0:
        return "insufficient_data", 0.0

    first_half_avg = sum(avg_risk_scores[:half]) / half
    second_half_avg = sum(avg_risk_scores[half:]) / (len(avg_risk_scores) - half)

    if first_half_avg > 0:
        risk_change_pct = ((second_half_avg - first_half_avg) / first_half_avg) * 100
    else:
        risk_change_pct = 0.0

    if risk_change_pct > _TREND_STABILITY_THRESHOLD_PCT:
        return "increasing", risk_change_pct
    if risk_change_pct < -_TREND_STABILITY_THRESHOLD_PCT:
        return "decreasing", risk_change_pct
    return "stable", risk_change_pct


def _calculate_trend_metrics(history: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Calculate trend metrics from historical prediction data.

    Issue #569: Computes trend direction, percentage changes, and averages.

    Args:
        history: List of prediction snapshots (oldest first)

    Returns:
        Dict containing trend analysis metrics
    """
    if not history:
        return {}

    # A change of the files read is not a change of the code (#24591).
    compared = comparable_history(history)
    avg_risk_scores = [h.get("average_risk_score", 0) for h in compared]
    high_risk_counts = [h.get("high_risk_count", 0) for h in compared]
    # None, not zero, when no entry can be compared.
    overall_avg = round(sum(avg_risk_scores) / len(compared), 2) if compared else None
    avg_high_risk = round(sum(high_risk_counts) / len(compared), 1) if compared else None

    # Calculate trend direction using extracted helper
    trend_direction, risk_change_pct = _calculate_trend_direction(avg_risk_scores)

    return {
        "data_points": trend_data_points(history),
        "summary": {
            "overall_average_risk": overall_avg,
            "average_high_risk_files": avg_high_risk,
            "trend_direction": trend_direction,
            "risk_change_percentage": round(risk_change_pct, 1),
            "data_point_count": len(compared),
            "period_start": compared[0].get("timestamp") if compared else None,
            "period_end": compared[-1].get("timestamp") if compared else None,
        },
        "risk_level_trends": _calculate_risk_level_trends(compared),
    }


def _calculate_risk_level_trends(history: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Calculate per-risk-level trends over time.

    Issue #569: Tracks how each risk level (critical, high, medium, etc.) changes.
    """
    if not history:
        return {}

    trends = {}

    for level in [s.value for s in Severity.risk_ladder()]:
        counts = [h.get(f"{level}_count", h.get("risk_distribution", {}).get(level, 0)) for h in history]
        if counts:
            avg = sum(counts) / len(counts)
            latest = counts[-1] if counts else 0
            earliest = counts[0] if counts else 0

            if earliest > 0:
                change_pct = ((latest - earliest) / earliest) * 100
            else:
                change_pct = 0 if latest == 0 else 100

            trends[level] = {
                "average": round(avg, 1),
                "latest": latest,
                "change_percentage": round(change_pct, 1),
            }

    return trends


# ============================================================================
# REST Endpoints
# ============================================================================


#: Files one call into the analytics pool reads and scores.
_ANALYSIS_CHUNK_FILES = 200


def _analyze_chunk(
    files: List[Path], root: Path, change_freq: Dict[str, int], bug_history: Dict[str, int]
) -> List[Dict[str, Any]]:
    judged = (_analyze_single_file(path, root, change_freq, bug_history) for path in files)
    return [result for result in judged if result is not None]


async def _analyze_files_parallel(
    files: List[Path],
    root: Path,
    change_freq: Dict[str, int],
    bug_history: Dict[str, int],
) -> List[Dict[str, Any]]:
    """
    Analyze files off the event loop, a chunk at a time.

    Issue #609: Extracted helper shared by all endpoints. One chunk runs at a time, so a large
    source leaves the analytics pool's other workers to other requests.
    """
    analyzed: List[Dict[str, Any]] = []
    for start in range(0, len(files), _ANALYSIS_CHUNK_FILES):
        chunk = files[start : start + _ANALYSIS_CHUNK_FILES]
        analyzed += await run_in_analytics_executor(_analyze_chunk, chunk, root, change_freq, bug_history)
    return analyzed


def _analyze_single_file(
    file_path: Path,
    root: Path,
    change_freq: Dict[str, int],
    bug_history: Dict[str, int],
) -> Dict[str, Any] | None:
    """Analyze a single file for bug risk (Issue #398: extracted); blocking. ``None``: it cannot be read."""
    rel_path = source_relative_path(file_path, root)

    complexity = _complexity_of(file_path)
    change_count = change_freq.get(rel_path, 0)
    bug_count = bug_history.get(rel_path, 0)

    try:
        file_stat = file_path.stat()
    except OSError as e:  # gone since the walk: counted as not analyzed, the scan goes on
        logger.warning("Failed to read %s, left out of the analysis: %s", rel_path, e)
        return None
    factors = {
        "complexity": complexity,
        "change_frequency": min(100, change_count * 10),
        "bug_history": min(100, bug_count * 15),
        "test_coverage": 50,  # Would need actual coverage data
        "file_size": min(100, file_stat.st_size / 500),
    }

    risk_score = sum(
        factors.get(factor.value, 0) * weight for factor, weight in RISK_WEIGHTS.items() if factor.value in factors
    )

    return _build_file_risk_dict(rel_path, risk_score, factors, bug_count)


async def _judge_files(source_id: str, include_pattern: str | None, limit: int | None) -> tuple[list, int, bool]:
    """Every matching file of the source (or the first ``limit``) judged, how many match in all, and
    whether the Git history was read; if not, its factors count as zero."""
    root = await scan_root(source_id)
    bug_history, change_freq, (files, total_files) = await asyncio.gather(
        get_git_bug_history(root),
        get_file_change_frequency(root),
        run_in_analytics_executor(find_files, root, include_pattern, limit),
    )
    history_read = bug_history is not None and change_freq is not None
    judged = await _analyze_files_parallel(files, root, change_freq or {}, bug_history or {})
    return judged, total_files, history_read


async def _queued_full_result(source_id: str) -> dict | None:
    """The newest queued run's result, if it covered the whole source and no sync has come after it."""
    latest = await get_latest_task_result(source_scoped_prefix(_REDIS_PREFIX, source_id)) or {}
    result = latest.get("result")
    if not result or not result.get("whole_source"):
        return None
    return None if await predates_last_sync(source_id, latest.get("completed_at")) else result


async def _all_files_judged(source_id: str, include_pattern: str | None) -> tuple[list, int]:
    """All matching files judged: from a stored result of all of them while there is one, else now."""
    stored = await get_cached_prediction(source_id, include_pattern, None)
    if not stored and include_pattern is None:
        stored = await _queued_full_result(source_id)
    if stored:
        return stored["files"], stored["total_files"]
    judged, total_files, _ = await _judge_files(source_id, include_pattern, None)
    return judged, total_files


async def _safe_store_prediction_history(
    source_id: str,
    total_files: int,
    high_risk_count: int,
    risk_distribution: Dict[str, int],
    analyzed_files: List[Dict[str, Any]],
    file_set: str = CODE_FILE_SET,
    history_read: bool = True,
) -> None:
    """
    Wrapper for fire-and-forget prediction history storage with error logging.

    Issue #569: Ensures exceptions from background tasks are properly logged
    instead of being silently swallowed when using asyncio.create_task().
    """
    try:
        await _store_prediction_history(
            source_id,
            total_files=total_files,
            high_risk_count=high_risk_count,
            risk_distribution=risk_distribution,
            analyzed_files=analyzed_files,
            file_set=file_set,
            history_read=history_read,
        )
    except Exception as e:
        logger.error("Background prediction history storage failed: %s", e, exc_info=True)


async def _run_bug_analysis(
    source_id: str, include_pattern: str | None = None, limit: int | None = None
) -> dict[str, Any]:
    """Run full bug prediction analysis pipeline.

    Issue #1341: Extracted from predict_bug_risk_for_codebase to keep endpoint under
    65-line limit. Ref: predict_bug_risk_for_codebase. Scans only the clone of ``source_id`` (#18030).
    """
    analyzed_files, total_files, history_read = await _judge_files(source_id, include_pattern, limit)
    if not analyzed_files:
        return no_data_response(no_files_message(include_pattern), files=[], summary={})

    analyzed_files.sort(key=lambda x: x["risk_score"], reverse=True)
    high_risk = sum(1 for f in analyzed_files if f["risk_score"] >= 60)

    risk_dist = {level.value: 0 for level in RiskLevel.score_ladder()}
    for f in analyzed_files:
        level = get_bug_risk_level(f["risk_score"])
        risk_dist[level.value] += 1

    asyncio.create_task(
        _safe_store_prediction_history(
            source_id,
            total_files=total_files,
            high_risk_count=high_risk,
            risk_distribution=risk_dist,
            analyzed_files=analyzed_files,
            file_set=include_pattern or CODE_FILE_SET,
            history_read=history_read,
        )
    )

    return {
        "status": "success",
        "timestamp": datetime.now(tz=timezone.utc).isoformat(),
        **coverage(len(analyzed_files), total_files),
        "high_risk_count": high_risk,
        "files": analyzed_files[:limit],
        "from_cache": False,
        "whole_source": include_pattern is None and limit is None and history_read,
    }


@router.get("/analyze", response_model=BugPredictionAnalysisResponse, dependencies=_SOURCE_ACCESS)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="analyze_codebase",
    error_code_prefix="ANALYTICS_BUG_PREDICTION",
)
async def predict_bug_risk_for_codebase(
    source_id: SourceIdQuery,
    admin_check: bool = Depends(check_admin_permission),
    include_pattern: str | None = Query(None, description="File pattern to include; none: the code files"),
    limit: int | None = Query(None, ge=1, le=100000, description="Maximum files to analyze; none: all"),
    refresh: bool = Query(False, description="Force refresh, bypass cache"),
) -> dict[str, Any]:
    """
    Analyze codebase for bug risk (Issue #543: no demo data).
    Issue #744: Requires admin authentication.
    Issue #1341: Results cached in Redis for 5 minutes.
    """
    await scan_root(source_id)  # 404 for a source with no checkout, not a swallowed no_data
    try:
        if not refresh:
            cached = await get_cached_prediction(source_id, include_pattern, limit)
            if cached:
                cached["from_cache"] = True
                return cached

        response_data = await _run_bug_analysis(source_id, include_pattern, limit)

        if response_data.get("status") == "success":
            await set_cached_prediction(source_id, include_pattern, limit, response_data)

        return response_data

    except Exception as e:
        logger.error("Failed to analyze codebase: %s", e, exc_info=True)
        return no_data_response("Analysis failed", files=[], summary={})


def _build_analysis_result(
    analyzed_files: list[dict[str, Any]],
    total: int,
    limit: int,
) -> dict[str, Any]:
    """Build the final result dict for a completed analysis (#1418)."""
    analyzed_files.sort(key=lambda x: x["risk_score"], reverse=True)
    high_risk = sum(1 for f in analyzed_files if f["risk_score"] >= 60)
    risk_dist = {level.value: 0 for level in RiskLevel.score_ladder()}
    for f in analyzed_files:
        level = get_bug_risk_level(f["risk_score"])
        risk_dist[level.value] += 1
    return {
        "status": "success",
        "timestamp": datetime.now(tz=timezone.utc).isoformat(),
        "total_files": total,
        "analyzed_files": len(analyzed_files),
        "high_risk_count": high_risk,
        "files": analyzed_files[:limit],
        "from_cache": False,
        "_risk_dist": risk_dist,
    }


@router.get("/cached", response_model=BugPredictionCachedResponse, dependencies=_SOURCE_ACCESS)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_cached_bug_prediction",
    error_code_prefix="ANALYTICS_BUG_PREDICTION",
)
async def get_cached_bug_prediction(source_id: SourceIdQuery):
    """Return the latest completed bug prediction result of ONE source (#1540, #18030)."""
    return await cached_task_result(_REDIS_PREFIX, source_id, AnalysisSection.BUG_PREDICTION)


@router.post("/analyze", response_model=BugPredictionAnalyzeResponse, dependencies=_SOURCE_ACCESS)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="start_bug_analysis",
    error_code_prefix="ANALYTICS_BUG_PREDICTION",
)
async def start_bug_analysis(
    source_id: SourceIdQuery,
    admin_check: bool = Depends(check_admin_permission),
    include_pattern: str | None = Query(None, description="File pattern to include; none: the code files"),
    limit: int | None = Query(None, ge=1, le=100000, description="Maximum files to analyze; none: all"),
):
    """Enqueue bug prediction analysis of ONE source as a Celery task (GH#6505, #18030)."""
    await scan_root(source_id)
    result = run_bug_prediction_analysis.delay(source_id, include_pattern, limit)
    await store_latest_task_id(source_scoped_prefix(_REDIS_PREFIX, source_id), result.id)
    return {"task_id": result.id, "status": "pending"}


@router.get("/status/{task_id}", response_model=BugPredictionStatusResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_bug_prediction_status",
    error_code_prefix="ANALYTICS_BUG_PREDICTION",
)
async def get_bug_prediction_status(
    task_id: str,
    admin_check: bool = Depends(check_admin_permission),
):
    """Get bug prediction task status."""
    return known_task_status_or_404(task_id)


add_clear_stuck_route(
    router,
    "/tasks/clear-stuck",
    name="clear_stuck_bug_tasks",
    error_prefix="ANALYTICS_BUG_PREDICTION",
    response_model=BugPredictionClearStuckResponse,
)


@router.get("/high-risk", response_model=BugPredictionHighRiskResponse, dependencies=_SOURCE_ACCESS)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_high_risk_files",
    error_code_prefix="ANALYTICS_BUG_PREDICTION",
)
async def get_high_risk_files(
    source_id: SourceIdQuery,
    admin_check: bool = Depends(check_admin_permission),
    threshold: float = Query(60, ge=0, le=100),
    limit: int = Query(20, ge=1, le=100),
    include_pattern: str | None = Query(None, description="File pattern to include; none: the code files"),
) -> dict[str, Any]:
    """
    Get files with high bug risk (Issue #543: no demo data).
    Issue #744: Requires admin authentication.

    Returns files with risk score above the threshold.
    """
    await scan_root(source_id)  # 404 for a source with no checkout, not a swallowed no_data
    try:
        analyzed_files, total_files = await _all_files_judged(source_id, include_pattern)
        if not analyzed_files:
            return no_data_response(no_files_message(include_pattern), files=[], summary={})

        # Filter high-risk files
        high_risk_files = [f for f in analyzed_files if f["risk_score"] >= threshold]
        high_risk_files.sort(key=lambda x: x["risk_score"], reverse=True)

        return {
            "status": "success",
            "threshold": threshold,
            **coverage(len(analyzed_files), total_files),
            "high_risk_count": len(high_risk_files),
            "files": high_risk_files[:limit],
        }

    except Exception as e:
        logger.error("Failed to get high-risk files: %s", e, exc_info=True)
        return no_data_response("Analysis failed", files=[], summary={})


def _build_file_risk_response(file_path: str, factors: dict, bug_history: dict) -> dict:
    """Build file risk response from factors (Issue #398: extracted)."""
    risk_score = sum(factors.get(f.value, 0) * w for f, w in RISK_WEIGHTS.items() if f.value in factors)
    return {
        "file_path": file_path,
        "risk_score": round(risk_score, 1),
        "risk_level": get_bug_risk_level(risk_score).value,
        "factors": factors,
        "factor_weights": {k.value: v for k, v in RISK_WEIGHTS.items()},
        "bug_count_history": bug_history.get(file_path, 0),
        "prevention_tips": get_prevention_tips(factors),
        "suggested_tests": get_suggested_tests(file_path, factors),
        "recommendation": get_bug_risk_recommendation(risk_score),
    }


@router.get("/file/{file_path:path}", response_model=BugPredictionFileResponse, dependencies=_SOURCE_ACCESS)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_file_risk",
    error_code_prefix="ANALYTICS_BUG_PREDICTION",
)
async def get_file_risk(
    file_path: str,
    source_id: SourceIdQuery,
    admin_check: bool = Depends(check_admin_permission),
) -> dict[str, Any]:
    """
    Get detailed risk assessment for a specific file (Issue #543: no demo data).
    Issue #744: Requires admin authentication.
    """
    root = await scan_root(source_id)
    path = await asyncio.to_thread(file_in_source, root, file_path)

    try:
        # Issue #664: Parallelize independent data fetches
        complexity, bug_history, change_freq, file_stat = await asyncio.gather(
            analyze_file_complexity(str(path)),
            get_git_bug_history(root),
            get_file_change_frequency(root),
            asyncio.to_thread(path.stat),
        )
        bug_history, change_freq = bug_history or {}, change_freq or {}

        factors = {
            "complexity": complexity,
            "change_frequency": min(100, change_freq.get(file_path, 0) * 10),
            "bug_history": min(100, bug_history.get(file_path, 0) * 15),
            "test_coverage": 50,
            "file_size": min(100, file_stat.st_size / 500),
        }

        response = _build_file_risk_response(file_path, factors, bug_history)
        response["status"] = "success"
        return response

    except Exception as e:
        logger.error("Failed to analyze file %s: %s", file_path, e, exc_info=True)
        return no_data_response(f"Analysis failed for {file_path}", files=[], summary={})


# Heatmap legend configuration (Issue #398: extracted)
_HEATMAP_LEGEND = {
    "critical": {"min": 80, "color": "#ef4444"},
    "high": {"min": 60, "color": "#f97316"},
    "medium": {"min": 40, "color": "#eab308"},
    "low": {"min": 20, "color": "#22c55e"},
    "minimal": {"min": 0, "color": "#3b82f6"},
}


def _group_files_by_directory(files: list) -> list:
    """Group files by top-level directory (Issue #398: extracted)."""
    groups: dict[str, list[dict]] = {}
    for f in files:
        parts = f["file_path"].split("/")
        group = parts[0] if len(parts) > 1 else "root"
        groups.setdefault(group, []).append(f)

    heatmap_data = []
    for group_name, group_files in groups.items():
        avg_risk = sum(f["risk_score"] for f in group_files) / len(group_files)
        heatmap_data.append(
            {
                "name": group_name,
                "value": round(avg_risk, 1),
                "file_count": len(group_files),
                "risk_level": get_bug_risk_level(avg_risk).value,
                "files": group_files,
            }
        )
    return sorted(heatmap_data, key=lambda x: x["value"], reverse=True)


def _get_flat_heatmap_data(files: list) -> list:
    """Get flat heatmap data (Issue #398: extracted)."""
    return [
        {
            "name": f["file_path"],
            "value": f["risk_score"],
            "risk_level": get_bug_risk_level(f["risk_score"]).value,
        }
        for f in sorted(files, key=lambda x: x["risk_score"], reverse=True)
    ]


def _heatmap_data(analyzed_files: list, grouping: str, limit: int) -> list:
    """The heatmap over all judged files; of the files themselves the ``limit`` riskiest are listed."""
    shown = sorted(analyzed_files, key=lambda x: x["risk_score"], reverse=True)[:limit]
    if grouping != "directory":
        return _get_flat_heatmap_data(shown)
    listed = {f["file_path"] for f in shown}
    groups = _group_files_by_directory(analyzed_files)
    for group in groups:
        group["files"] = [f for f in group["files"] if f["file_path"] in listed]
    return groups


@router.get("/heatmap", response_model=BugPredictionHeatmapResponse, dependencies=_SOURCE_ACCESS)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_risk_heatmap",
    error_code_prefix="ANALYTICS_BUG_PREDICTION",
)
async def get_risk_heatmap(
    source_id: SourceIdQuery,
    admin_check: bool = Depends(check_admin_permission),
    grouping: str = Query("directory", pattern=r"^(directory|module|flat)\z"),
    include_pattern: str | None = Query(None, description="File pattern to include; none: the code files"),
    limit: int = Query(100, ge=1, le=300, description="Files listed; every matching file is judged"),
) -> dict[str, Any]:
    """
    Get risk heatmap data for visualization (Issue #543: no demo data).
    Issue #744: Requires admin authentication.
    """
    await scan_root(source_id)  # 404 for a source with no checkout, not a swallowed no_data
    try:
        analyzed_files, total_files = await _all_files_judged(source_id, include_pattern)
        if not analyzed_files:
            return no_data_response(no_files_message(include_pattern), files=[], summary={})

        data = await run_in_analytics_executor(_heatmap_data, analyzed_files, grouping, limit)

        return {
            "status": "success",
            "grouping": grouping if grouping == "directory" else "flat",
            **coverage(len(analyzed_files), total_files),
            "data": data,
            "legend": _HEATMAP_LEGEND,
        }

    except Exception as e:
        logger.error("Failed to generate heatmap: %s", e, exc_info=True)
        return no_data_response("Heatmap generation failed", files=[], summary={})


@router.get("/trends", response_model=BugPredictionTrendsResponse, dependencies=_SOURCE_ACCESS)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_prediction_trends",
    error_code_prefix="ANALYTICS_BUG_PREDICTION",
)
async def get_prediction_trends(
    source_id: SourceIdQuery,
    admin_check: bool = Depends(check_admin_permission),
    period: str = Query("30d", pattern=r"^(7d|30d|90d)\z"),
) -> dict[str, Any]:
    """
    Get historical bug prediction accuracy trends.
    Issue #744: Requires admin authentication.

    Issue #569: Returns real trend data from stored prediction history.
    Prediction history is automatically captured each time /analyze is called.

    Args:
        period: Time period to analyze - "7d", "30d", or "90d"

    Returns:
        Trend analysis including:
        - data_points: Time-series data for charting
        - summary: Overall trend metrics (direction, average risk, change %)
        - risk_level_trends: Per-level (critical, high, etc.) trend analysis
    """
    # Parse period to days
    period_days = {"7d": 7, "30d": 30, "90d": 90}.get(period, 30)

    # Fetch historical prediction data
    history = await _get_prediction_history(period_days, source_id)

    if not history:
        return no_data_response(
            f"No prediction history available for period '{period}'. "
            "Run /bug-prediction/analyze to start collecting trend data.",
            files=[],
            summary={},
        )

    # Calculate trend metrics
    trend_metrics = _calculate_trend_metrics(history)

    return {
        "status": "success",
        "period": period,
        "period_days": period_days,
        **trend_metrics,
    }


def _calculate_risk_distribution(analyzed_files: list) -> dict[str, int]:
    """
    Calculate risk level distribution from analyzed files. Issue #620.

    Args:
        analyzed_files: List of analyzed file dictionaries

    Returns:
        Dict mapping risk level names to counts
    """
    risk_dist = {level.value: 0 for level in RiskLevel.score_ladder()}
    for f in analyzed_files:
        level = get_bug_risk_level(f["risk_score"])
        risk_dist[level.value] += 1
    return risk_dist


def _aggregate_risk_factors(analyzed_files: list) -> list[tuple[str, float]]:
    """
    Aggregate risk factors across all files, sorted by total score. Issue #620.

    Args:
        analyzed_files: List of analyzed file dictionaries

    Returns:
        Sorted list of (factor_name, total_score) tuples
    """
    factor_totals: dict[str, float] = {}
    for f in analyzed_files:
        for factor, score in f["factors"].items():
            factor_totals[factor] = factor_totals.get(factor, 0) + score
    return sorted(factor_totals.items(), key=lambda x: x[1], reverse=True)


def _generate_summary_recommendations(risk_dist: dict[str, int], analyzed_files: list) -> list[str]:
    """
    Generate recommendations based on risk analysis. Issue #620.

    Args:
        risk_dist: Risk distribution dictionary
        analyzed_files: List of analyzed file dictionaries

    Returns:
        List of recommendation strings
    """
    high_risk_count = risk_dist.get("high", 0) + risk_dist.get("critical", 0)
    recommendations = []

    if high_risk_count > 0:
        recommendations.append(f"Focus testing efforts on {high_risk_count} high-risk files")

    # Get top 3 highest risk files
    top_risky = sorted(analyzed_files, key=lambda x: x["risk_score"], reverse=True)[:3]
    for f in top_risky:
        if f["risk_score"] >= 60:
            recommendations.append(f"Review {f['file_path']} (risk score: {f['risk_score']:.1f})")

    if not recommendations:
        recommendations.append("All files are within acceptable risk levels")

    return recommendations[:5]


@router.get("/summary", response_model=BugPredictionSummaryResponse, dependencies=_SOURCE_ACCESS)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_prediction_summary",
    error_code_prefix="ANALYTICS_BUG_PREDICTION",
)
async def get_prediction_summary(
    source_id: SourceIdQuery,
    admin_check: bool = Depends(check_admin_permission),
    include_pattern: str | None = Query(None, description="File pattern to include; none: the code files"),
    limit: int | None = Query(None, ge=1, le=100000, description="Maximum files to analyze; none: all"),
) -> dict[str, Any]:
    """
    Get summary of bug predictions and risk assessment (Issue #543: no demo data).
    Issue #744: Requires admin authentication.
    Issue #620: Refactored to use extracted helper methods.

    Returns high-level metrics for dashboard display.
    """
    await scan_root(source_id)  # 404 for a source with no checkout, not a swallowed no_data
    try:
        analyzed_files, total_files, _ = await _judge_files(source_id, include_pattern, limit)
        if not analyzed_files:
            return no_data_response(no_files_message(include_pattern), files=[], summary={})

        # Issue #620: Extracted to helper methods
        risk_dist = _calculate_risk_distribution(analyzed_files)
        top_factors = _aggregate_risk_factors(analyzed_files)
        recommendations = _generate_summary_recommendations(risk_dist, analyzed_files)
        high_risk_count = risk_dist.get("high", 0) + risk_dist.get("critical", 0)

        return {
            "status": "success",
            "timestamp": datetime.now(tz=timezone.utc).isoformat(),
            "total_files_analyzed": len(analyzed_files),
            **coverage(len(analyzed_files), total_files),
            "high_risk_files": high_risk_count,
            "risk_distribution": risk_dist,
            "top_risk_factors": [
                {
                    "factor": f[0].replace("_", " ").title(),
                    "total_score": round(f[1], 1),
                    "average": round(f[1] / len(analyzed_files), 1),
                }
                for f in top_factors[:5]
            ],
            "recommendations": recommendations,
        }

    except Exception as e:
        logger.error("Failed to generate summary: %s", e, exc_info=True)
        return no_data_response("Summary generation failed", files=[], summary={})


@router.get("/factors", response_model=BugPredictionRiskFactorsResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_risk_factors",
    error_code_prefix="ANALYTICS_BUG_PREDICTION",
)
async def get_risk_factors(
    admin_check: bool = Depends(check_admin_permission),
) -> dict[str, Any]:
    """
    Get all risk factors and their weights.
    Issue #744: Requires admin authentication.

    Returns factor definitions and how they contribute to risk scores.
    """
    return {
        "factors": [
            {
                "name": factor.value,
                "display_name": factor.value.replace("_", " ").title(),
                "weight": weight,
                "weight_percentage": f"{weight * 100:.0f}%",
                "description": _get_factor_description(factor),
            }
            for factor, weight in RISK_WEIGHTS.items()
        ],
        "total_weight": sum(RISK_WEIGHTS.values()),
        "scoring": {
            "critical": "80-100: Immediate attention required",
            "high": "60-79: Prioritize for review",
            "medium": "40-59: Monitor regularly",
            "low": "20-39: Standard maintenance",
            "minimal": "0-19: Low priority",
        },
    }


def _get_factor_description(factor: BugRiskFactor) -> str:
    """Get human-readable description for a risk factor."""
    descriptions = {
        BugRiskFactor.COMPLEXITY: "Code complexity measured by nesting depth, conditionals, and function count",
        BugRiskFactor.CHANGE_FREQUENCY: "How often the file has been modified in the last 90 days",
        BugRiskFactor.BUG_HISTORY: "Number of bug fixes historically associated with this file",
        BugRiskFactor.TEST_COVERAGE: "Inverse of test coverage - higher score means less coverage",
        BugRiskFactor.CODE_AGE: "Age of the code since last major refactor",
        BugRiskFactor.AUTHOR_EXPERIENCE: "Experience level of recent contributors",
        BugRiskFactor.FILE_SIZE: "File size in lines of code",
        BugRiskFactor.DEPENDENCY_COUNT: "Number of imports and dependencies",
    }
    return descriptions.get(factor, "Unknown factor")


@router.post("/record-bug", response_model=BugPredictionRecordBugResponse, dependencies=_SOURCE_ACCESS)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="record_bug",
    error_code_prefix="ANALYTICS_BUG_PREDICTION",
)
async def record_bug(
    source_id: SourceIdQuery,
    admin_check: bool = Depends(check_admin_permission),
    file_path: str = None,
    description: str = "",
    severity: str = "medium",
) -> dict[str, Any]:
    """
    Record a new bug for model improvement.
    Issue #744: Requires admin authentication.

    Updates prediction accuracy based on actual bug occurrences.
    """
    try:
        from autobot_shared.redis_client import get_redis_client

        redis = get_redis_client(async_client=False, database="analytics")
        if redis:
            bug_record = {
                "file_path": file_path,
                "description": description,
                "severity": severity,
                "recorded_at": datetime.now(tz=timezone.utc).isoformat(),
            }
            # Issue #361 - avoid blocking
            await asyncio.to_thread(
                redis.lpush, scoped_key("bug_prediction:recorded_bugs", source_id), json.dumps(bug_record)
            )
            await asyncio.to_thread(
                redis.ltrim, scoped_key("bug_prediction:recorded_bugs", source_id), 0, 999
            )  # Keep last 1000

            return {
                "status": "recorded",
                "bug": bug_record,
                "message": "Bug recorded for model improvement",
            }
    except Exception as e:
        logger.warning("Failed to record bug in Redis: %s", e)

    return {
        "status": "recorded",
        "bug": {
            "file_path": file_path,
            "description": description,
            "severity": severity,
        },
        "message": "Bug recorded (local only)",
    }
