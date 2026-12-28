# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Project State Tracking - Tracking Functions Module

Functions for tracking errors, API calls, and user interactions.

Part of Issue #381 - God Class Refactoring
"""

import asyncio
import functools
import inspect
from typing import Any, Callable, Dict

from autobot_shared.async_compat import fire_and_forget
from autobot_shared.logging_manager import get_logger

from .counters import raise_counters
from .types import SIGNIFICANT_INTERACTIONS

logger = get_logger(__name__)


async def track_error_to_redis() -> None:
    """Count one error outside an API call, for the error rate."""
    await raise_counters("error_count")


async def track_api_call_to_redis(response_status: int | None = None) -> None:
    """Count one API call, and an error too when the server answered 5xx.

    Per-endpoint counts are not repeated here: the analytics controller keeps them (#23835).
    """
    metrics = ["api_calls", "error_count"] if is_server_error(response_status) else ["api_calls"]
    await raise_counters(*metrics)


async def track_user_interaction_to_redis() -> None:
    """Count one user interaction. Counts per kind are kept by the user behavior analytics (#23835)."""
    await raise_counters("user_interactions")


def is_server_error(response_status: int | None) -> bool:
    """Whether a response status says the server failed, rather than that the request was wrong."""
    return response_status is not None and response_status >= 500


def is_significant_interaction(interaction_type: str) -> bool:
    """Check if an interaction type is considered significant"""
    return interaction_type in SIGNIFICANT_INTERACTIONS


# ============================================================================
# Error Tracking Decorator and Helpers
# ============================================================================


def _handle_sync_error_tracking(error: Exception, func: Callable, args: tuple, kwargs: dict) -> None:
    """Handle error tracking for sync functions"""
    error_context = {
        "function": func.__name__,
        "module": func.__module__,
        "args": str(args)[:200],
        "kwargs": str(kwargs)[:200],
    }

    try:
        asyncio.get_running_loop()
        # A running loop exists — schedule as a task
        _schedule_error_tracking(error, error_context)
    except RuntimeError:
        # No running loop — run synchronously
        try:
            _run_error_tracking(error, error_context)
        except Exception:
            logger.error("Error in %s: %s", func.__name__, error)
    except Exception:
        logger.error("Error in %s: %s", func.__name__, error)


def _schedule_error_tracking(error: Exception, context: Dict[str, Any]) -> None:
    """Schedule error tracking in running event loop"""
    # Import here to avoid circular imports
    from . import track_system_error

    fire_and_forget(track_system_error(error, context), name="system-error-tracking")


def _run_error_tracking(error: Exception, context: Dict[str, Any]) -> None:
    """Run error tracking from sync error handlers.

    #7469: was bare asyncio.run() — crashes if this sync helper is
    invoked from an async caller (e.g. an exception handler on an
    async path that delegates via thread executor). The shared
    run_or_schedule helper handles both sync and in-loop contexts.
    """
    # Import here to avoid circular imports.
    from autobot_shared.async_compat import run_or_schedule

    from . import track_system_error

    run_or_schedule(track_system_error(error, context))


def error_tracking_decorator(func: Callable) -> Callable:
    """Decorator to automatically track errors in functions"""

    if inspect.iscoroutinefunction(func):

        @functools.wraps(func)
        async def async_wrapper(*args, **kwargs):
            """Async wrapper that tracks errors before re-raising."""
            try:
                return await func(*args, **kwargs)
            except Exception as e:
                # Import here to avoid circular imports
                from . import track_system_error

                await track_system_error(
                    e,
                    {
                        "function": func.__name__,
                        "module": func.__module__,
                        "args": str(args)[:200],
                        "kwargs": str(kwargs)[:200],
                    },
                )
                raise

        return async_wrapper
    else:

        @functools.wraps(func)
        def sync_wrapper(*args, **kwargs):
            """Sync wrapper that tracks errors before re-raising."""
            try:
                return func(*args, **kwargs)
            except Exception as e:
                _handle_sync_error_tracking(e, func, args, kwargs)
                raise

        return sync_wrapper
