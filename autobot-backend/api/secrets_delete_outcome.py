# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The audit record of a delete from the secrets file store, and the HTTP error a failed one maps to (#21204).

:func:`audited_legacy_delete` is that record, for every route that deletes such an entry (#19510).

The route records ``attempted`` before it writes. Every way the delete then fails must leave an outcome
record after it, or the trail reads as a bare intent: ``denied`` for a refusal (permission, dependents, any
other non-2xx such as the lock-timeout and vault-not-configured 503s), ``failed`` for a missing secret or an
unexpected error. :func:`outcome_for` is the one mapping; the main route and
``envelope_secrets_delete.audited_delete`` both call it (#21506). Records carry
identifiers and the exception CLASS name only, never ``exc.detail`` or a message (``secrets_audit``: those can
echo a value).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import HTTPException, Request, status

from api.secrets_audit import remember_actor
from autobot_shared.http_refusal import fixed_refusal
from autobot_shared.logging_manager import get_logger
from services.audit.audit import AuditAction
from services.audit_logger import AuditResult
from services.envelope_secrets_service import (
    AmbiguousSecretError,
    SecretAccessError,
    SecretConflictError,
    SecretNotFoundError,
)
from services.secret_names import ReservedSecretNameError, refuse_reserved_secret_name

logger = get_logger(__name__)

#: ``audit_secret_op``, passed in by the route so a test (or an operator) that replaces it on ``api.secrets``
#: governs every record of the request.
Audit = Callable[..., Awaitable[Any]]


def _http_outcome(exc: HTTPException) -> tuple[AuditResult, str]:
    """The (result, reason) a non-2xx response is recorded as."""
    if exc.status_code == 404:
        return "failed", "not_found"
    if exc.status_code == 409:
        return "denied", "has_dependents"
    return "denied", "http_%d" % exc.status_code


def outcome_for(exc: BaseException) -> tuple[AuditResult, str]:
    """The (result, reason) a failed delete is recorded as, on every delete route.

    A missing secret is ``failed`` / ``not_found`` whether it surfaces as an HTTP 404 or as
    ``SecretNotFoundError``, as the ACCESS and UPDATE records already do (#21506).
    """
    if isinstance(exc, HTTPException):
        return _http_outcome(exc)
    if isinstance(exc, PermissionError):
        return "denied", "permission_denied"
    if isinstance(exc, SecretNotFoundError):
        return "failed", "not_found"
    if isinstance(exc, AmbiguousSecretError):
        return "denied", "ambiguous"  # #17850: several same-name copies; none is chosen by order
    if isinstance(exc, ReservedSecretNameError):
        return "denied", "reserved_name"  # #17850: the connector: prefix is the connector writer's
    if isinstance(exc, SecretConflictError):
        return "denied", exc.reason  # #17850: the name is taken by an inactive or differing secret
    return "failed", type(exc).__name__


#: The HTTP status each recorded reason implies; the body is the shared fixed text for that status
#: (``autobot_shared.http_refusal``), never an exception message, secret id or owner reference (#21539, #21559).
_STATUS_FOR_REASON: dict[str, int] = {
    "not_found": status.HTTP_404_NOT_FOUND,
    "permission_denied": status.HTTP_403_FORBIDDEN,
    "ambiguous": status.HTTP_409_CONFLICT,
    "inactive": status.HTTP_409_CONFLICT,
    "value_differs": status.HTTP_409_CONFLICT,
    "reserved_name": status.HTTP_409_CONFLICT,
}

#: The fixed 409 text per conflict reason (#17850): says what to do, carries no id, name or value.
_CONFLICT_DETAIL: dict[str, str] = {
    "ambiguous": "Conflict: several secrets share this name; an administrator must resolve the duplicates",
    "inactive": "Conflict: a deactivated secret holds this name; delete it first, then create the secret again",
    "value_differs": "Conflict: a secret with this name already holds a different value; rotate it instead",
    "reserved_name": "Conflict: the 'connector:' name prefix is reserved for connector credentials; pick another name",
}

#: What a create route turns into :func:`error_for`'s answer (#17850); one tuple, so no route words its own.
CREATE_REFUSALS = (
    SecretAccessError,
    SecretNotFoundError,
    ValueError,
    AmbiguousSecretError,
    SecretConflictError,
    ReservedSecretNameError,
)


def checked_secret_name(name: str) -> str:
    """*name* unchanged, or the fixed 409 when a user-facing rename asks for a reserved one (#17850)."""
    try:
        refuse_reserved_secret_name(name)
    except ReservedSecretNameError as exc:
        raise error_for(exc) from None
    return name


def creation_status(secret: object) -> int:
    """201 for a new secret, 200 when the same value already existed under that name (#17850)."""
    return status.HTTP_200_OK if getattr(secret, "already_existed", False) else status.HTTP_201_CREATED


def invalid_request_error(exc: BaseException) -> HTTPException:
    """The fixed-text 400 for a validation failure; the message is not returned, only its class is logged (#21559)."""
    logger.warning("secret request rejected as invalid: %s", type(exc).__name__)
    return fixed_refusal(status.HTTP_400_BAD_REQUEST)


def error_for(exc: BaseException) -> HTTPException | None:
    """The HTTP error a non-HTTP secret failure is answered with, or None to keep the caller's behaviour.

    Not found is 404 and permission denied is 403, the status the audit record of the same failure implies.
    An ``HTTPException`` already carries its status, so it is never rewritten here.
    """
    if isinstance(exc, HTTPException):
        return None
    reason = outcome_for(exc)[1]
    code = _STATUS_FOR_REASON.get(reason)
    if code == status.HTTP_409_CONFLICT:
        return HTTPException(status_code=code, detail=_CONFLICT_DETAIL[reason])
    return None if code is None else fixed_refusal(code)


def public_reason(exc: BaseException) -> str | None:
    """The fixed text a chat reply may show for *exc*, or None when only the log may say more (#21900).

    An ``HTTPException`` counts with one of the fixed 409 texts, or with a coded detail (``{"code", "message"}``, such
    as the missing fields of an infrastructure host): its message is fixed, while a plain detail could be any text.
    """
    if isinstance(exc, HTTPException):
        if exc.detail in _CONFLICT_DETAIL.values():
            return exc.detail
        coded = exc.detail if isinstance(exc.detail, dict) else {}
        return coded.get("message") if "code" in coded else None
    known = error_for(exc)
    return known.detail if known else None


def fixed_secret_error_for(exc: BaseException) -> HTTPException | None:
    """The fixed-text 403 / 404 for a refused or missing secret on an envelope route, or None (#21559).

    The answer is :func:`error_for`'s, never ``str(exc)``: the message carries the caller-supplied secret id,
    the owner reference and, on a dependency route, free text. The log line carries the exception CLASS and the
    audit REASON only: the message text is not logged, because it holds an id that cannot be isolated to hash
    with ``secret_log_ref`` and a CR/LF-bearing string (``REDACTION_BOUNDARY.md``). The audit record is written
    by the route, unchanged.
    """
    known = error_for(exc)
    if known is not None:
        logger.warning("envelope secret request refused: %s (%s)", type(exc).__name__, outcome_for(exc)[1])
    return known


async def record_delete_failure(
    audit: Audit, secret_id: str, request: Request, exc: Exception, *, intent_recorded: bool
) -> HTTPException:
    """Record the outcome of the failed delete *exc* and return the HTTP error the route raises.

    ``intent_recorded`` is False while the ``attempted`` record is itself unwritten: an HTTP error then IS
    that record failing ("audit trail unavailable", 503), and a second record would only fail the same way.
    """
    if isinstance(exc, HTTPException) and not intent_recorded:
        return exc
    result, reason = outcome_for(exc)
    await audit("DELETE", secret_id, request, result, reason=reason)
    if isinstance(exc, HTTPException):
        return exc
    known = error_for(exc)
    if known is not None:
        return known
    logger.error("Failed to delete secret: %s", type(exc).__name__)
    return HTTPException(status_code=500, detail="Failed to delete secret")


def _record_revocation(record: Callable[..., Any], user: dict | None, secret_id: str, request: Request) -> None:
    record(
        user_id=str((user or {}).get("user_id", "unknown")),
        action=AuditAction.API_KEY_REVOKE,
        resource_type="secret",
        resource_id=secret_id,
        ip_address=request.client.host if request.client else "unknown",
        session_id=None,
        outcome="success",
    )


async def audited_legacy_delete(
    secret_id: str,
    request: Request,
    delete: Callable[[str], Awaitable[None]],
    *,
    audit: Audit,
    record: Callable[..., Any],
    auth: Callable[[], Any],
) -> None:
    """Run *delete*, given the caller's user id, between the ``attempted`` record and its outcome (#20557).

    *audit*, *record* and *auth* are the route module's ``audit_secret_op``, ``audit_record`` and
    ``get_auth_middleware``. An unwritten first record stops the delete.
    """
    intent_recorded = False
    try:
        user = auth().get_user_from_request(request)
        owner_id = remember_actor(request, user)
        await audit("DELETE", secret_id, request, "attempted", required=True, phase="before_write")
        intent_recorded = True
        await delete(owner_id)
        _record_revocation(record, user, secret_id, request)
        await audit("DELETE", secret_id, request, phase="completed")
    except Exception as exc:  # #21204: every failure leaves an outcome after the intent
        raise await record_delete_failure(audit, secret_id, request, exc, intent_recorded=intent_recorded)
