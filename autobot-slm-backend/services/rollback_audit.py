# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The audit trail entry for a rollback (#20214).

A rollback is written to ``audit_logs`` (the audit trail's system of record) through the one row
constructor, ``audit_row``. The first entry is committed BEFORE the run starts: if the trail cannot
record the request, the rollback is refused rather than run unrecorded. ``outcome`` is one of
``success`` / ``denied`` / ``failed`` / ``error`` and nothing else.

``success`` on the first entry means "authorised and about to run" (``details.phase`` says so); how
the run ended is the update-all job and ``GET /code-sync/update-all/report``. When the run ends in
the same process an entry with the final outcome is added; a run cut by the SLM's own restart
finishes in a process that does not know it was a rollback, so that last entry is not written.

A change that commits in its caller's transaction (a vault write, #22656) is two entries: an ``attempted`` one
before the commit, and through :func:`finish_with_transaction` a ``finished`` one linked to it by
``details.attempt_id``. It says ``success``, ``failed`` (rolled back, no COMMIT sent) or ``error`` (a COMMIT was
started and never confirmed, so the change may have landed). An ``attempted`` entry without one is unconfirmed.
The word and the link are those of ``services/audit/outcome.py`` in the backend.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import TYPE_CHECKING, Any

from autobot_shared.logging_manager import get_logger

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlalchemy.orm import Session, SessionTransaction

logger = get_logger(__name__)

#: ``AuditAction.CODE_ROLLBACK`` in autobot-backend/services/audit/taxonomy.py.
ACTION = "code.rollback"
RESOURCE_TYPE = "code_version"

SUCCESS, DENIED, FAILED, ERROR = "success", "denied", "failed", "error"
OUTCOMES = frozenset({SUCCESS, DENIED, FAILED, ERROR})
#: Not an outcome: the change was authorised and has not ended yet.
ATTEMPTED = "attempted"

PHASE_REQUESTED = "requested"
PHASE_FINISHED = "finished"

#: ``Session.info`` keys: the attempts waiting for the open transaction to end, and its outcome so far.
_ATTEMPTS, _OUTCOME = "_audit_attempts", "_audit_outcome"


class AuditRowUnavailable(Exception):
    """An ``audit_logs`` row could not be made durable."""


class RollbackAuditUnavailable(Exception):
    """The entry could not be made durable."""


async def record_audit_step(
    *,
    action: str,
    resource_type: str,
    resource: str | None,
    actor: str | None,
    outcome: str,
    phase: str,
    event_id: str | None = None,
    **details: Any,
) -> None:
    """Commit one ``audit_logs`` row through ``audit_row``; the SLM's one writer of that table (#20214, #22033).

    Raises ``ValueError`` for an outcome outside ``OUTCOMES`` (``ATTEMPTED`` is accepted too) and
    ``AuditRowUnavailable`` when the row cannot be stored; each caller turns the latter into its own "refuse,
    nothing was done" error. *event_id* is the row's id, for a caller that links a second row to it.
    """
    if outcome not in OUTCOMES and outcome != ATTEMPTED:
        raise ValueError(f"unknown audit outcome: {outcome!r}")
    from autobot_shared.user_management.audit_rows import audit_row
    from user_management.database import get_slm_session

    try:
        async with get_slm_session() as session:
            session.add(
                audit_row(
                    action=action,
                    resource_type=resource_type,
                    resource=resource,
                    actor=actor,
                    outcome=outcome,
                    details={"phase": phase, **details},
                    event_id=event_id,
                )
            )
    except Exception as exc:
        logger.error("%s: audit entry could not be stored (%s)", action, type(exc).__name__)
        raise AuditRowUnavailable(type(exc).__name__) from exc


async def record_attempt(db: AsyncSession, *, phase: str, **step: Any) -> None:
    """Commit the ``attempted`` entry of a change in *db*'s open transaction; its finished entry follows by itself.

    Raises ``AuditRowUnavailable`` when it cannot be stored: the caller then changes nothing.
    """
    attempt_id = str(uuid.uuid4())
    await record_audit_step(**step, outcome=ATTEMPTED, phase=phase, event_id=attempt_id)
    finish_with_transaction(db, {**step, "attempt_id": attempt_id})


def finish_with_transaction(db: AsyncSession, step: dict[str, Any]) -> None:
    """Write *step*'s ``finished`` entry when *db*'s open transaction ends, whoever commits or rolls it back.

    ``success`` after a commit, ``error`` when a COMMIT was started and not confirmed, else ``failed``. It hangs on
    the session's own events, so a route, a service and a session scope are covered without a call of their own.
    """
    from sqlalchemy import event  # local: the callers' unit tests load this module without SQLAlchemy

    session = db.sync_session
    if _ATTEMPTS not in session.info:
        session.info[_ATTEMPTS] = []
        event.listen(session, "before_commit", _note_commit_started)
        event.listen(session, "after_commit", _note_commit)
        event.listen(session, "after_transaction_end", _finish_attempts)
    session.info[_ATTEMPTS].append(step)


def _note_commit_started(session: Session) -> None:
    """From here the end is unknown until ``after_commit``: a lost connection does not say whether the COMMIT landed.

    The event comes before the commit's own flush. Flushing first keeps a write the database refuses a known
    failure: it raises here, before any COMMIT is sent.
    """
    if session.info[_ATTEMPTS] and not session.in_nested_transaction():
        session.flush()
        session.info[_OUTCOME] = ERROR


def _note_commit(session: Session) -> None:
    if not session.in_nested_transaction():  # a released savepoint is not the commit
        session.info[_OUTCOME] = SUCCESS


def _finish_attempts(session: Session, transaction: SessionTransaction) -> None:
    """The outermost transaction ended: one finished entry per attempt made in it.

    Cancelled meanwhile, it names every attempt it could not confirm in the log and lets the cancellation through.
    """
    if transaction.parent is not None:  # a flush or a savepoint inside it
        return
    from sqlalchemy.util import await_only  # local: as in finish_with_transaction

    outcome = session.info.pop(_OUTCOME, FAILED)
    steps, session.info[_ATTEMPTS] = session.info[_ATTEMPTS], []
    for position, step in enumerate(steps):
        try:
            await_only(_record_finished(step, outcome))  # an AsyncSession runs its events where this may await
        except asyncio.CancelledError:
            for left in steps[position:]:
                _log_unconfirmed(left, outcome)
            raise


async def _record_finished(step: dict[str, Any], outcome: str) -> None:
    """The change has landed or not by now, so an entry that cannot be stored is logged, never raised."""
    try:
        await record_audit_step(**step, outcome=outcome, phase=PHASE_FINISHED)
    except AuditRowUnavailable:
        _log_unconfirmed(step, outcome)


def _log_unconfirmed(step: dict[str, Any], outcome: str) -> None:
    logger.error(
        "%s: attempt %s ended '%s' but its finished entry was not confirmed stored; it reads as unconfirmed",
        step["action"],
        step["attempt_id"],
        outcome,
    )


async def record_rollback(*, actor: str | None, commit: str | None, outcome: str, phase: str, **details: Any) -> None:
    """Commit one audit entry; raises ``RollbackAuditUnavailable`` when it cannot be stored."""
    try:
        await record_audit_step(
            action=ACTION,
            resource_type=RESOURCE_TYPE,
            resource=commit,
            actor=actor,
            outcome=outcome,
            phase=phase,
            **details,
        )
    except AuditRowUnavailable as exc:
        raise RollbackAuditUnavailable(str(exc)) from exc
