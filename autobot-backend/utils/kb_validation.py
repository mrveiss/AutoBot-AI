# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Reusable Knowledge Base Validation Utilities

This module provides reusable patterns for handling knowledge base initialization
failures across all API endpoints, preventing recurring "NoneType has no attribute"
errors.

Pattern: Always validate KB exists before use, provide clear error messages.
"""

from functools import wraps
from typing import Callable, NoReturn

from fastapi import HTTPException, Request
from redis.exceptions import RedisError

from autobot_shared.logging_manager import get_logger
from knowledge_factory import get_or_create_knowledge_base

logger = get_logger(__name__)

#: The errors that mean the store could not be read. Anything else is a defect in our code: it stays a 500, and must
#: not raise the alert that tells an operator to check Redis (#23994).
KB_READ_ERRORS = (RedisError, OSError, TimeoutError)


def raise_kb_unavailable(endpoint: str, read_error: Exception | None = None) -> NoReturn:
    """Count and raise a 503: the KB is not initialised, or ``read_error`` stopped the read (#5407).

    Never answer with an empty 200 instead: a client cannot tell that from an empty knowledge base (#23994).
    """
    from knowledge.metrics import autobot_kb_degradation_total

    reason = "redis_down" if read_error else "kb_uninit"
    autobot_kb_degradation_total.labels(endpoint=endpoint, reason=reason).inc()
    logger.error("Knowledge base not available for %s (%s): %s", endpoint, reason, read_error or "not initialised")
    problem = "could not be read" if read_error else "failed to initialize"
    raise HTTPException(
        status_code=503,
        detail={
            "error": "Knowledge base unavailable",
            "message": f"The knowledge base {problem}. Please check server logs or contact administrator.",
            "operation": endpoint,
            "code": "KB_READ_FAILED" if read_error else "KB_INIT_FAILED",
        },
    ) from read_error


async def ensure_knowledge_base(req: Request, operation: str = "operation"):
    """
    Ensure knowledge base exists or raise clear HTTP error.

    This is the REUSABLE PATTERN for all KB endpoints.

    Args:
        req: FastAPI Request object
        operation: Operation name for error message

    Returns:
        KnowledgeBase instance (guaranteed not None)

    Raises:
        HTTPException: 503 if KB initialization failed

    Example:
        >>> kb = await ensure_knowledge_base(req, "search facts")
        >>> # kb is guaranteed not None here
        >>> results = kb.search(query)
    """
    kb = await get_or_create_knowledge_base(req.app)

    if kb is None:
        raise_kb_unavailable(operation)

    return kb


def require_knowledge_base(operation: str = "operation"):
    """
    Decorator that ensures knowledge base exists before endpoint executes.

    This is the REUSABLE DECORATOR pattern for KB endpoints.

    Args:
        operation: Operation name for error messages

    Returns:
        Decorator that injects 'kb' parameter

    Example:
        >>> @router.get("/facts")
        >>> @require_knowledge_base("get facts")
        >>> async def get_facts(req: Request, kb=None):
        >>>     # kb is guaranteed not None, injected by decorator
        >>>     return kb.get_all_facts()

    Note:
        Endpoint function must have 'req: Request' parameter and 'kb=None' parameter
    """

    def decorator(func: Callable):
        """Create async wrapper that injects validated knowledge base."""

        @wraps(func)
        async def wrapper(*args, **kwargs):
            """Inject validated knowledge base into endpoint function."""
            # Extract Request object from args or kwargs
            req = None
            for arg in args:
                if isinstance(arg, Request):
                    req = arg
                    break

            if req is None:
                req = kwargs.get("req") or kwargs.get("request")

            if req is None:
                raise ValueError(
                    f"@require_knowledge_base decorator requires endpoint to have 'req: Request' parameter. "
                    f"Endpoint: {func.__name__}"
                )

            # Get KB or raise error
            kb = await ensure_knowledge_base(req, operation)

            # Inject KB into kwargs
            kwargs["kb"] = kb

            # Call original function
            return await func(*args, **kwargs)

        return wrapper

    return decorator
