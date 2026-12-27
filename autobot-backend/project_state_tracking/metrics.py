# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Project State Tracking Metrics Module

Metric calculations and Redis interactions for state tracking.

Part of Issue #381 - God Class Refactoring
"""

from datetime import datetime, timedelta, timezone
from typing import Any, List

from autobot_shared.logging_manager import get_logger

from .counters import count_last_24_hours, counters_available, hourly_key, read_counters, session_counts
from .models import StateSnapshot
from .types import TrackingMetric

logger = get_logger(__name__)


async def get_redis_metric(key: str, default: int = 0) -> int:
    """The value of one counter key, or ``default`` when it was never raised or Redis cannot be read."""
    counts = await read_counters([key])
    return counts[0] or default if counts else default


async def get_error_rate() -> float:
    """Errors per 100 API calls in the current hour; 0.0 when Redis cannot be read."""
    counts = await read_counters([hourly_key("error_count"), hourly_key("api_calls")])
    if counts is None:
        return 0.0
    errors, api_calls = counts
    return round(errors / max(api_calls, 1) * 100, 2)


async def get_user_interactions_count() -> int:
    """User interactions in the last 24 hours."""
    return await count_last_24_hours("user_interactions")


async def get_api_calls_count() -> int:
    """API calls in the last 24 hours."""
    return await count_last_24_hours("api_calls")


def calculate_progression_velocity(
    state_history: List[StateSnapshot],
) -> float:
    """Calculate rate of phase progression over last 7 days"""
    if len(state_history) < 2:
        return 0.0

    # Look at last 7 days of data
    seven_days_ago = datetime.now(tz=timezone.utc) - timedelta(days=7)
    recent_snapshots = [s for s in state_history if s.timestamp >= seven_days_ago]

    if len(recent_snapshots) < 2:
        return 0.0

    # Calculate change in phase completion
    first_completion = recent_snapshots[0].system_metrics.get(TrackingMetric.PHASE_COMPLETION, 0)
    last_completion = recent_snapshots[-1].system_metrics.get(TrackingMetric.PHASE_COMPLETION, 0)

    days_elapsed = (recent_snapshots[-1].timestamp - recent_snapshots[0].timestamp).days or 1

    return (last_completion - first_completion) / days_elapsed


async def get_metrics_summary(error_boundary_manager: Any | None = None) -> dict:
    """Get a comprehensive summary of tracked metrics"""
    try:
        return {
            "error_tracking": {
                "current_error_rate": await get_error_rate(),
                "total_errors_tracked": session_counts["error_count"],
                "last_update": datetime.now(tz=timezone.utc).isoformat(),
            },
            "api_tracking": {
                "total_api_calls_24h": await get_api_calls_count(),
                "current_session_calls": session_counts["api_calls"],
                "last_update": datetime.now(tz=timezone.utc).isoformat(),
            },
            "user_interactions": {
                "total_interactions_24h": await get_user_interactions_count(),
                "current_session_interactions": session_counts["user_interactions"],
                "last_update": datetime.now(tz=timezone.utc).isoformat(),
            },
            "system_health": {
                "redis_connected": await counters_available(),
                "error_boundary_available": error_boundary_manager is not None,
                "tracking_active": True,
            },
        }
    except Exception as e:
        logger.error("Error getting metrics summary: %s", e)
        return {"error": "Failed to retrieve metrics summary"}
