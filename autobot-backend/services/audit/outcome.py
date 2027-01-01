# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Attempt and outcome rows for an audit-first control (#21375).

A control that must be on the trail BEFORE it runs writes an ``attempted`` row, changes state, then writes
the outcome row (``success``, ``denied`` or ``failed``) linked to it by ``attempt_id``. The trail then never
claims a change that did not happen: a bare ``attempted`` row is an intent, and only its own ``success`` row
counts it as done. This is the ONE implementation of that shape: the heartbeat controls call it directly and
the secret routes reach it through ``api.secrets_audit.audit_secret_op``; no route writes its own pair. A service
that is not a route (an approval action, a bridge) uses :func:`record_control_attempt` and
:func:`record_control_outcome` and refuses with its own error type when the attempt comes back ``None`` (#22130).
"""

import time
import uuid
from dataclasses import replace
from typing import Any

from fastapi import HTTPException

from autobot_shared.logging_manager import get_logger
from services.audit import audit as audit_store
from services.audit.taxonomy import AuditEvent

logger = get_logger(__name__)

ATTEMPTED = "attempted"
SUCCESS = "success"
FAILED = "failed"
DENIED = "denied"  # a refusal (permission, dependents, a conflict): nothing was changed on purpose
ERROR = "error"  # the control raised or was cancelled part-way, so how far it got is not known (#22130)

OTHER = "other"  # not a result of the operation vocabulary; never written, only counted and shown

#: Every spelling a writer stores for each operation result (#21513). Rows keep the word they were written with; the
#: figures, the list's result filter and ``result_group`` on each row read them through this one table. A word not
#: listed (``approved``, ``verified``, ``pending``, ``accepted``, ``partial``, ``unknown``, ``warning``, ...) is
#: neither a success nor a failure: a decision, a state, or an outcome nobody can tell.
_SPELLINGS: dict[str, frozenset[str]] = {
    SUCCESS: frozenset({SUCCESS, "ok", "granted", "released", "completed"}),
    DENIED: frozenset({DENIED, "blocked", "refused", "rejected", "not_owned"}),
    FAILED: frozenset({FAILED, "failure", "lost"}),
    ERROR: frozenset({ERROR, "cancelled", "redis_error", "redis_unavailable"}),
    ATTEMPTED: frozenset({ATTEMPTED, "admitted"}),
}
_GROUP_OF = {spelling: group for group, spellings in _SPELLINGS.items() for spelling in spellings}


def result_group(outcome: str) -> str:
    """The operation result a stored *outcome* counts as, or :data:`OTHER`."""
    return _GROUP_OF.get(outcome, OTHER)


def outcomes_in_group(result: str) -> frozenset[str]:
    """Every stored outcome that counts as *result*."""
    return _SPELLINGS.get(result, frozenset({result}))


#: Stable log marker: a bare ``attempted`` row whose change happened can be found by searching for it.
OUTCOME_MISSING_MARKER = "AUDIT_OUTCOME_MISSING"

#: The fixed 503 text of an attempt that could not be written; a caller's tests and clients match on it.
AUDIT_UNAVAILABLE_DETAIL = "Audit trail unavailable; nothing was changed"


def attempt_unrecorded() -> HTTPException:
    """The 503 for an attempt row that could not be written: nothing has been changed."""
    return HTTPException(status_code=503, detail=AUDIT_UNAVAILABLE_DETAIL)


async def _written(event: AuditEvent) -> bool:
    """Whether the durable row was committed; a write that raises is a failed write, logged by class name only."""
    try:
        return await audit_store.record_committed(event)
    except Exception as exc:  # noqa: BLE001 -- an audit write is reported by its caller, never allowed to escape
        logger.error("audit: write of %s raised %s", event.action, type(exc).__name__)
        return False


async def build_audit_event(operation: str, result: str = SUCCESS, **fields: Any) -> AuditEvent:
    """The event ``audit_log`` would write for *fields*, built the same way and not written."""
    from services.audit_logger import get_audit_logger  # noqa: PLC0415 -- audit_logger imports the audit package

    return (await get_audit_logger()).event(operation, result, **fields)


async def _attempt_row(event: AuditEvent, refusal: str = "refusing the action") -> AuditEvent | None:
    """Write *event* as the ``attempted`` row; the event as written, or None (logged) when it was not committed."""
    attempt = replace(event, outcome=ATTEMPTED)
    if not await _written(attempt):
        logger.error("audit: attempt row for %s (%s) was not written; %s", event.action, event.id, refusal)
        return None
    return attempt


async def record_audit_attempt(event: AuditEvent) -> AuditEvent:
    """Durably record the intent; raise 503 when the write fails so nothing is changed.

    This is the one place the ``attempted`` result is stamped, whatever outcome *event* was built with. Returns
    the event as written (its id is the ``attempt_id`` the outcome row links to).
    """
    attempt = await _attempt_row(event, "refusing with 503")
    if attempt is None:
        raise attempt_unrecorded()
    return attempt


async def record_control_attempt(operation: str, **fields: Any) -> AuditEvent | None:
    """The ``attempted`` row of a non-route control, built from ``audit_log``'s *fields* (``user_id``, ``resource``,
    ``details``, ...) and written durably; None when it could not be built or committed.

    The caller must then change nothing and refuse in its own vocabulary (an exception, a result object).
    """
    try:
        event = await build_audit_event(operation, ATTEMPTED, **fields)
    except Exception as exc:  # noqa: BLE001 -- an unbuildable record is an unwritten one
        logger.error("audit: could not build the %s attempt: %s", operation, type(exc).__name__)
        return None
    return await _attempt_row(event)


async def record_audit_outcome(
    event: AuditEvent, outcome: str, failure: str | None = None, *, attempt_id: str | None = None
) -> bool:
    """Record how the attempt ended, linked to it by ``attempt_id``; False (logged) when the write fails.

    *failure* is an exception class name or a fixed reason, never a message: exception text can echo a value.
    The change has already happened or failed by now, so an unwritable outcome is logged, not raised.
    *attempt_id* is the id of the attempt row when *event* is the outcome's own event rather than the
    attempt's (the default: the attempt's event is reused and its id is the link).
    """
    link = attempt_id or event.id
    metadata = {**(event.metadata or {}), "attempt_id": link}
    if failure:
        metadata["failure"] = failure
    written = await _written(replace(event, id=str(uuid.uuid4()), outcome=outcome, metadata=metadata))
    if not written:
        logger.error(
            "%s attempt_id=%s control=%s agent=%s outcome=%s approval_id=%s: the attempt row has no outcome row",
            OUTCOME_MISSING_MARKER,
            link,
            event.action,
            event.resource_id,
            outcome,
            ((event.metadata or {}).get("details") or {}).get("approval_id"),  # the approval an operator traces it to
        )
    return written


async def record_control_outcome(
    attempt: AuditEvent, outcome: str, failure: str | None = None, details: dict[str, Any] | None = None
) -> bool:
    """How a :func:`record_control_attempt` ended: its own row, linked by ``attempt_id``, with *details* added to the
    attempt's. False (logged under ``OUTCOME_MISSING_MARKER``) when it could not be written; never raises."""
    meta = dict(attempt.metadata or {})
    meta["details"] = {**(meta.get("details") or {}), **(details or {})}
    event = replace(attempt, metadata=meta, occurred_at=time.time())
    return await record_audit_outcome(event, outcome, failure)
