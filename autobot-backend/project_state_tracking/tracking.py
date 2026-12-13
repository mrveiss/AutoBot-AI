# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Project State Tracking - Tracking Functions Module

Functions for tracking errors, API calls, and user interactions.

Part of Issue #381 - God Class Refactoring
"""

from datetime import datetime, timezone
from typing import Any, Dict

from autobot_shared.logging_manager import get_logger
from constants.ttl_constants import TTL_24_HOURS

from .types import REDIS_METRIC_KEYS, SIGNIFICANT_INTERACTIONS

logger = get_logger(__name__)


async def track_error_to_redis(
    redis_client: Any,
    error: Exception,
    context: Dict[str, Any] | None = None,
) -> None:
    """Track an error occurrence to Redis for error rate calculation"""
    try:
        if not redis_client:
            return

        current_hour = datetime.now(tz=timezone.utc).replace(minute=0, second=0, microsecond=0)
        error_key = f"{REDIS_METRIC_KEYS['error_count']}:{current_hour.timestamp()}"

        # Issue #379: Batch Redis operations using pipeline
        async with redis_client.pipeline() as pipe:
            await pipe.incr(error_key)
            await pipe.expire(error_key, TTL_24_HOURS)  # Expire after 24 hours
            await pipe.execute()

    except Exception as e:
        logger.error("Failed to track error to Redis: %s", e)


async def track_api_call_to_redis(
    redis_client: Any,
    endpoint: str,
    method: str = "GET",
    response_status: int | None = None,
) -> None:
    """Track an API call to Redis for metrics"""
    try:
        if not redis_client:
            return

        current_hour = datetime.now(tz=timezone.utc).replace(minute=0, second=0, microsecond=0)
        api_key = f"{REDIS_METRIC_KEYS['api_calls']}:{current_hour.timestamp()}"
        endpoint_key = f"autobot:metrics:endpoints:{endpoint}:calls"

        # Issue #379: Batch all Redis operations using pipeline
        async with redis_client.pipeline() as pipe:
            # Increment API call count for this hour
            await pipe.incr(api_key)
            await pipe.expire(api_key, TTL_24_HOURS)  # Expire after 24 hours
            # Track specific endpoint stats
            await pipe.incr(endpoint_key)
            await pipe.expire(endpoint_key, TTL_24_HOURS)
            await pipe.execute()

        logger.debug("API call tracked: %s %s -> %s", method, endpoint, response_status)

    except Exception as e:
        logger.error("Failed to track API call to Redis: %s", e)


async def track_user_interaction_to_redis(
    redis_client: Any,
    interaction_type: str,
    user_id: str | None = None,
    context: Dict[str, Any] | None = None,
) -> None:
    """Track a user interaction to Redis for metrics"""
    try:
        if not redis_client:
            return

        current_hour = datetime.now(tz=timezone.utc).replace(minute=0, second=0, microsecond=0)
        interaction_key = f"{REDIS_METRIC_KEYS['user_interactions']}:{current_hour.timestamp()}"
        type_key = f"autobot:metrics:interaction_types:{interaction_type}:count"

        # Issue #379: Batch all Redis operations using pipeline
        async with redis_client.pipeline() as pipe:
            # Increment user interaction count for this hour
            await pipe.incr(interaction_key)
            await pipe.expire(interaction_key, TTL_24_HOURS)  # Expire after 24 hours
            # Track interaction types
            await pipe.incr(type_key)
            await pipe.expire(type_key, TTL_24_HOURS)
            await pipe.execute()

        logger.debug("User interaction tracked: %s by %s", interaction_type, user_id)

    except Exception as e:
        logger.error("Failed to track user interaction to Redis: %s", e)


def is_significant_interaction(interaction_type: str) -> bool:
    """Check if an interaction type is considered significant"""
    return interaction_type in SIGNIFICANT_INTERACTIONS
