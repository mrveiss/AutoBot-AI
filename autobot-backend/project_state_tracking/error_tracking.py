# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Project State Tracking - Error Tracking Decorator Module

Sits above ``tracker.py`` (the singleton) while ``tracking.py`` stays below it: the tracker
imports the Redis helpers in ``tracking.py``, so the decorator that calls the tracker cannot
live there without a cycle (#17586).
"""

import asyncio
import functools
import inspect
from typing import Any, Callable, Dict

from autobot_shared.async_compat import fire_and_forget, run_or_schedule
from autobot_shared.logging_manager import get_logger

from .tracker import get_state_tracker

logger = get_logger(__name__)


async def track_system_error(error: Exception, context: Dict[str, Any] | None = None):
    """Convenience function to track system errors from anywhere in the codebase."""
    try:
        tracker = get_state_tracker()
        await tracker.track_error(error, context)
    except Exception as e:
        logger.error("Failed to track system error: %s", e)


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
    fire_and_forget(track_system_error(error, context), name="system-error-tracking")


def _run_error_tracking(error: Exception, context: Dict[str, Any]) -> None:
    """Run error tracking from sync error handlers.

    #7469: was bare asyncio.run() — crashes if this sync helper is
    invoked from an async caller (e.g. an exception handler on an
    async path that delegates via thread executor). The shared
    run_or_schedule helper handles both sync and in-loop contexts.
    """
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
