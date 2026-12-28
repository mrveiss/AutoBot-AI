# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Error Handling Utilities for AutoBot

DEPRECATED, no production caller (#14426). Error handling lives in ``autobot_shared``; use what stands there:

- ``log_error`` -> ``logger.exception``, or ``with_error_handling`` on a route. This one also writes the exception's
  ``details`` into the message, which nothing redacts.
- ``error_context`` -> ``autobot_shared.error_boundaries.with_error_boundary``, which also records the error.
  It has no ``reraise=False``: the error always goes on. When no recovery handler deals with it, the caller may get
  an ``ErrorBoundaryException`` with the original as its cause, so catch that as well when moving a call.
- ``safe_api_error`` -> ``autobot_shared.error_boundaries.with_error_handling``: it builds the answer of a failed
  route, with a trace id. The status follows from the exception's own ``error_category``; one without it, such as a
  ``ValueError``, takes the decorator's ``category``. That is ``SERVER_ERROR`` (500) unless the route names another.
- ``format_traceback`` -> ``logger.exception``, or ``traceback.format_exception`` for the text.
- ``with_default_on_error`` has no counterpart there, see its docstring. It is the one to wire in, not to copy, when
  code outside a route shall log an error and go on with a known value.

``retry`` and the circuit breaker are gone from here: ``autobot_shared.retry_mechanism`` (#17855) and
``autobot_shared.circuit_breaker`` (#18554) took over what they did better. The code stays, as unused code is not
deleted here without a decision (#10603).
"""

import functools
import inspect
import traceback
from contextlib import contextmanager
from typing import Any, Callable, TypeVar

from autobot_shared.logging_manager import get_logger
from exceptions import AutoBotError

logger = get_logger(__name__)

T = TypeVar("T")


def log_error(error: Exception, context: str | None = None, include_traceback: bool = True) -> None:
    """
    Log an error with appropriate context and detail level.

    Args:
        error: The exception to log
        context: Additional context about where the error occurred
        include_traceback: Whether to include full traceback
    """
    error_type = type(error).__name__
    error_msg = str(error)

    log_msg = f"{error_type}: {error_msg}"
    if context:
        log_msg = f"[{context}] {log_msg}"

    if isinstance(error, AutoBotError):
        # Log our custom errors at appropriate levels
        if hasattr(error, "details") and error.details:
            log_msg += f" | Details: {error.details}"
        logger.error(log_msg, exc_info=include_traceback)
    else:
        # Log unexpected errors at critical level
        logger.critical("Unexpected %s", log_msg, exc_info=True)


def with_default_on_error(
    default_return: Any = None,
    context: str | None = None,
    reraise: bool = False,
    error_types: tuple | None = None,
):
    """
    Decorator that logs an error and returns a caller-supplied default value.

    Renamed from ``with_error_handling`` (#14191): this module's decorator and
    ``autobot_shared.error_boundaries.decorators.with_error_handling`` shared that name
    with disjoint signatures and opposite behaviour on ``HTTPException`` — the
    other re-raises it to preserve intentional status codes, this one caught
    it like any other exception and returned ``default_return``. The name
    collision produced a materially wrong analysis in PR #14186 that had to
    be corrected after the fact.

    This decorator has **no importers anywhere in the tracked tree** (#14191
    audit: 257 ``with_error_handling`` imports, all resolving to the API
    decorator via ``autobot_shared.error_boundaries``). It is kept rather than
    deleted — per the no-deletion policy, unwired code is unfinished work, not
    debris — because it offers behaviour the API decorator does not: a plain
    "log and return this value" contract for non-endpoint code that has no
    HTTP response to shape, plus an ``error_types`` filter and an optional
    ``reraise`` escape hatch. Pick this one when a failure should degrade to a
    known-good value rather than become a structured API error; pick
    ``with_error_handling`` for anything that sits behind a FastAPI route.

    Args:
        default_return: Value to return on error
        context: Context string for logging
        reraise: Whether to re-raise the exception after handling
        error_types: Tuple of specific exception types to handle

    Raises:
        TypeError: if used bare (``@with_default_on_error`` with no
            parentheses), which would otherwise pass the decorated function as
            ``default_return`` and hand back the inner ``decorator`` instead of
            a wrapped function — the same defect #14186 found in the sibling
            decorator's only bare call site.
    """
    if callable(default_return):
        raise TypeError(
            "with_default_on_error() must be called with parentheses: "
            "use @with_default_on_error() or @with_default_on_error(default_return=...), "
            "not bare @with_default_on_error. A callable default_return is not "
            "supported; wrap it, e.g. default_return=(lambda: my_callable)()."
        )

    def decorator(func: Callable[..., T]) -> Callable[..., T]:
        """Inner decorator that wraps function with error handling."""

        @functools.wraps(func)
        def wrapper(*args, **kwargs) -> T:
            """Sync wrapper that catches and handles exceptions."""
            try:
                return func(*args, **kwargs)
            except Exception as e:
                if error_types and not isinstance(e, error_types):
                    raise

                log_error(e, context or f"{func.__module__}.{func.__name__}")

                if reraise:
                    raise
                return default_return

        @functools.wraps(func)
        async def async_wrapper(*args, **kwargs) -> T:
            """Async wrapper that catches and handles exceptions."""
            try:
                return await func(*args, **kwargs)
            except Exception as e:
                if error_types and not isinstance(e, error_types):
                    raise

                log_error(e, context or f"{func.__module__}.{func.__name__}")

                if reraise:
                    raise
                return default_return

        if inspect.iscoroutinefunction(func):
            return async_wrapper
        return wrapper

    return decorator


@contextmanager
def error_context(operation: str, reraise: bool = True):
    """
    Context manager for consistent error handling in code blocks.

    Usage:
        with error_context("database operation"):
            perform_database_operation()
    """
    try:
        yield
    except Exception as e:
        log_error(e, context=operation)
        if reraise:
            raise


# (Issue #315 - extracted) Helper function to build AutoBotError response
def _build_autobot_error_response(error: AutoBotError) -> dict:
    """Build response dictionary for AutoBotError"""
    response = {"error": error.safe_message, "error_type": type(error).__name__}
    # Include specific fields for certain error types
    if hasattr(error, "field") and error.field:
        response["field"] = error.field
    return response


def safe_api_error(error: Exception, request_id: str | None = None) -> dict:
    """
    Convert an exception to a safe API error response.

    Args:
        error: The exception to convert
        request_id: Optional request ID for tracking

    Returns:
        Dictionary safe for API response
    """
    # (Issue #315 - refactored) Extract AutoBotError handling to reduce nesting
    if isinstance(error, AutoBotError):
        response = _build_autobot_error_response(error)
    else:
        # Never expose internal error details
        response = {
            "error": "An internal error occurred",
            "error_type": "InternalError",
        }

    if request_id:
        response["request_id"] = request_id

    return response


def format_traceback(exc: Exception, limit: int = 10) -> str:
    """
    Format exception traceback for logging.

    Args:
        exc: The exception
        limit: Maximum number of stack frames to include

    Returns:
        Formatted traceback string
    """
    tb_lines = traceback.format_exception(type(exc), exc, exc.__traceback__, limit=limit)
    return "".join(tb_lines)


# Example usage patterns
"""
# Using the error handling decorator
@with_default_on_error(default_return=[], context="user data fetch")
def get_user_data(user_id: str) -> list:
    # This will log errors and return [] on failure
    return fetch_from_database(user_id)

# Using circuit breaker: the one implementation is autobot_shared.circuit_breaker (#18554)
from autobot_shared.circuit_breaker import circuit_breaker_sync

@circuit_breaker_sync("unstable_service")
def unstable_service_call():
    # After the default failure threshold, the circuit opens for the default recovery timeout
    return external_service.call()

# Using error context
with error_context("processing user request"):
    process_request()
    # Any exceptions will be logged with context
"""
