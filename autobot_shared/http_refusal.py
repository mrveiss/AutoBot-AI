# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The ONE refusal rule for HTTP routes (#21579, #21559): what a caller is told when an exception may not speak.

Company OS and the secret routes answer a refusal from this one table, so no route words a 403 or a 400 its own
way or lets exception text through. An exception is public by construction only when it carries a
``public_detail`` string.
"""

from __future__ import annotations

from fastapi import HTTPException, status

from autobot_shared.logging_manager import get_logger
from autobot_shared.security.redaction import safe_log_text, sanitize_log_value
from autobot_shared.user_management.user_service_errors import DuplicateUserError

logger = get_logger(__name__)

#: What a caller is told when an exception does not say what it may show, by status code (#21579). One table, so
#: no handler word a refusal differently or let exception text through.
REFUSAL_TEXT: dict[int, str] = {
    status.HTTP_400_BAD_REQUEST: "Invalid request",
    status.HTTP_401_UNAUTHORIZED: "Unauthorized",
    status.HTTP_403_FORBIDDEN: "Forbidden",
    status.HTTP_404_NOT_FOUND: "Not found",
    status.HTTP_409_CONFLICT: "Conflict",
    status.HTTP_422_UNPROCESSABLE_CONTENT: "Unprocessable request",
    status.HTTP_429_TOO_MANY_REQUESTS: "Too many requests",
    status.HTTP_503_SERVICE_UNAVAILABLE: "Service unavailable",
}
_REFUSAL_DEFAULT = "Request refused"


def refusal_text(status_code: int) -> str:
    """The one client wording for a refusal with *status_code* (#21943): ``REFUSAL_TEXT``, else the default."""
    return REFUSAL_TEXT.get(status_code, _REFUSAL_DEFAULT)


def http_refusal(status_code: int, exc: BaseException, *, scope: str) -> HTTPException:
    """The refusal for *exc*: its ``public_detail`` when it has one, else a fixed text by status (#21579).

    An exception is public by construction only when it carries a ``public_detail`` string. Its own
    message (``str(exc)``) is never the response: it can hold a driver message, a path, a company's
    data. The cause is logged once, redacted, with *scope* and the exception class.
    """
    public = getattr(exc, "public_detail", None)
    if isinstance(public, str):
        if public != str(exc):  # a redacted class: the dropped detail (ids, remedy) still reaches the log
            logger.info(
                "Refused %s with %s: %s: %s",
                status_code,
                sanitize_log_value(scope),
                type(exc).__name__,
                safe_log_text(exc),
            )
        return HTTPException(status_code=status_code, detail=public)
    logger.warning(
        "Refused %s with %s: %s: %s",
        status_code,
        sanitize_log_value(scope),
        type(exc).__name__,
        safe_log_text(exc),
    )
    return HTTPException(status_code=status_code, detail=refusal_text(status_code))


def refusal_text_keeping_public_reason(exc: BaseException, fixed: str) -> str:
    """``fixed`` alone, or ``fixed: reason`` when *exc* carries a non-empty str ``public_detail``.

    A wrapper that re-raises a refusal under its own fixed text calls this so a public reason is not lost (#21579).
    """
    detail = getattr(exc, "public_detail", None)
    return f"{fixed}: {detail}" if isinstance(detail, str) and detail else fixed


def fixed_refusal(status_code: int) -> HTTPException:
    """The refusal for *status_code* with its fixed text and nothing from any exception (#21559)."""
    return HTTPException(status_code=status_code, detail=refusal_text(status_code))


def duplicate_user_conflict(exc: DuplicateUserError) -> HTTPException:
    """The 409 for a ``DuplicateUserError``: names the conflicting field, never its value (#15736, #20505)."""
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=f"A user with this {exc.field} already exists",
    )
