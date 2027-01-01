# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Where approval rows are created and where their status changes (#17043).

Both callers of the platform approval service go through here: ``ApprovalGateService`` for unscoped
approvals, and a module for scoped ones. *scope* is an opaque value stored on the row (``company_id``);
this module compares it and never interprets it, and imports no module. What a module does with a
decision (hire an agent, raise a budget) stays in the module, which calls these functions and then
runs its own effects in the same transaction.

Every status change also appends one system ``ApprovalComment`` in the same transaction, so the row's
history survives the next change. Creation adds none: the row itself holds who asked and when.

Nothing here commits: the caller owns the transaction. Approval rows are never deleted, and no other
module may issue an UPDATE against them (``repo_tests/approval_rows_are_append_only_17043_test.py``).
"""

from __future__ import annotations

import uuid
from typing import Any, Collection, Dict

from sqlalchemy import Update, or_, select, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import literal

from autobot_shared.time_utils import now_utc
from models.approval import Approval, ApprovalComment, ApprovalStatus
from services.approval_record_fields import payload_hash_of
from services.approval_version import ApprovalContentChanged, SeenContent, content_version

#: Valid state transitions: source -> {allowed targets}
APPROVAL_TRANSITIONS = {
    ApprovalStatus.PENDING.value: {
        ApprovalStatus.APPROVED.value,
        ApprovalStatus.REJECTED.value,
        ApprovalStatus.REVISION_REQUESTED.value,
        ApprovalStatus.EXPIRED.value,
        ApprovalStatus.WITHDRAWN.value,
    },
    ApprovalStatus.REVISION_REQUESTED.value: {
        ApprovalStatus.APPROVED.value,
        ApprovalStatus.REJECTED.value,
    },
}


#: How every transition's history comment starts.
TRANSITION_NOTE_PREFIX = "Status "


def record_approval_transition(
    session: AsyncSession, approval_id: uuid.UUID, old: str, new: str, actor: str, note: str = ""
) -> None:
    """Append the history of one status change; *actor* is the verified caller, never a request value.

    Authored by ``system``, so it never reads as something a person wrote. The approval-gates reads
    return it with a platform approval, and the company decide answer with a company one.
    """
    body = f"{TRANSITION_NOTE_PREFIX}{old} -> {new} by {actor}.{note}"
    session.add(ApprovalComment(approval_id=approval_id, author="system", author_type="system", body=body))


def add_decision_comment(
    session: AsyncSession, approval_id: uuid.UUID, author: str, author_type: str, body: str | None
) -> None:
    """Store what the decider wrote, in the decision's own transaction; nothing for an empty *body*.

    *author* and *author_type* are the verified caller's, never a request value (#17056).
    """
    if body:
        session.add(ApprovalComment(approval_id=approval_id, author=author, author_type=author_type, body=body))


class ApprovalTransitionRefused(ValueError):
    """The row is expired, or not in a status the requested transition may start from."""


def is_approval_expired(approval: Approval) -> bool:
    """Whether the row's ``expires_at`` has passed, whether or not a sweeper has marked it yet."""
    return approval.expires_at is not None and approval.expires_at <= now_utc()


def require_same_content(approval: Approval, version: str | None) -> None:
    """Refuse a decision that names another *version* than the still-decidable row has (#23882)."""
    if version is None or approval.status not in APPROVAL_TRANSITIONS or is_approval_expired(approval):
        return  # nothing named, or nothing left to decide: the transition gives its own error
    if version != content_version(approval):
        raise ApprovalContentChanged(approval)


def approval_unexpired_clause():
    return or_(Approval.expires_at.is_(None), Approval.expires_at > now_utc())


def approval_scope_clause(scope: uuid.UUID | None):
    """Rows of exactly this scope; ``None`` is the unscoped platform queue."""
    return Approval.company_id.is_(None) if scope is None else Approval.company_id == scope


def pending_approval_clauses(scope: uuid.UUID | None) -> tuple:
    """WHERE clauses for the decidable rows of *scope*: pending and not expired."""
    return (
        approval_scope_clause(scope),
        Approval.status == ApprovalStatus.PENDING.value,
        approval_unexpired_clause(),
    )


async def add_pending_approval(session: AsyncSession, **columns: Any) -> Approval:
    """Add and flush a new PENDING row; *columns* carries its scope as ``company_id``."""
    approval = Approval(status=ApprovalStatus.PENDING.value, **columns)
    session.add(approval)
    await session.flush()
    return approval


def _claimable_from(new_status: ApprovalStatus, seen: SeenContent | None) -> list[str]:
    """The statuses a claim may start from; only the one that was shown, when the decider named it."""
    allowed = [src for src, targets in APPROVAL_TRANSITIONS.items() if new_status.value in targets]
    return [s for s in allowed if seen is None or seen.from_status in (None, s)]


async def claim_approval_transition(
    session: AsyncSession,
    approval_id: uuid.UUID,
    new_status: ApprovalStatus,
    decided_by: str | None,
    *,
    scope: uuid.UUID | None,
    unexpired_only: bool,
    seen: SeenContent | None = None,
) -> bool:
    """Atomically move a row to *new_status*; True only for the caller that won (#18413).

    One conditional UPDATE per allowed source status, so two concurrent decisions cannot both pass,
    and the one that matches says which status the row left. A row that moved from one allowed
    status to another between those UPDATEs matches none of them. Its status is then read under a
    row lock and claimed from there. With *seen*, only a row that still has that content matches (#23882).
    """
    allowed_from = _claimable_from(new_status, seen)
    conditions = [Approval.id == approval_id, approval_scope_clause(scope), *(seen.clauses if seen else ())]
    if unexpired_only:
        conditions.append(approval_unexpired_clause())
    values = {"status": new_status.value, "decided_by_user": decided_by, "decided_at": now_utc()}

    async def claim_from(source: str) -> bool:
        stmt = update(Approval).where(*conditions, Approval.status.in_([source])).values(**values)
        if (await session.execute(stmt.returning(Approval.id))).first() is None:
            return False
        record_approval_transition(session, approval_id, source, new_status.value, decided_by or "system")
        return True

    for source in allowed_from:
        if await claim_from(source):
            return True
    if len(allowed_from) < 2:
        return False
    locked_read = select(Approval.status).where(*conditions, Approval.status.in_(allowed_from)).with_for_update()
    held = (await session.execute(locked_read)).scalar_one_or_none()
    return held is not None and await claim_from(held)


async def lock_approval_for_decision(session: AsyncSession, approval_id: uuid.UUID) -> Approval | None:
    """The row, locked until the caller's transaction ends; for a decision whose effects share it.

    ``populate_existing``: the caller's tenant check may already have loaded the row into the session.
    Without it a decider that waited on the lock keeps that stale ``pending`` copy and could overwrite
    a committed decision.
    """
    result = await session.execute(
        select(Approval).where(Approval.id == approval_id).with_for_update().execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


async def decide_locked_approval(
    session: AsyncSession,
    approval: Approval,
    new_status: ApprovalStatus,
    decided_by: str,
    *,
    allowed_from: Collection[str],
) -> None:
    """Record a decision on a row held by :func:`lock_approval_for_decision`.

    *allowed_from* may only narrow :data:`APPROVAL_TRANSITIONS`, never widen it.
    """
    if is_approval_expired(approval):
        raise ApprovalTransitionRefused("expired")
    if approval.status not in allowed_from or new_status.value not in APPROVAL_TRANSITIONS.get(approval.status, ()):
        raise ApprovalTransitionRefused(f"cannot move from {approval.status} to {new_status.value}")
    record_approval_transition(session, approval.id, approval.status, new_status.value, decided_by)
    approval.status = new_status.value
    approval.decided_by_user = decided_by
    approval.decided_at = now_utc()
    await session.flush()


def _replaced_digests(approval: Approval, description: str | None, context: Dict[str, Any] | None) -> str:
    """sha256 of what a resubmit replaces. A digest, never the text: either field may hold something sensitive."""
    note = ""
    if description is not None and description != approval.description:
        note += f" Previous description sha256 {payload_hash_of(approval.description)}."
    if context is not None and context != approval.context:
        note += f" Previous context sha256 {payload_hash_of(approval.context)}."
    return note


def reopen_approval_for_review(
    session: AsyncSession,
    approval: Approval,
    description: str | None = None,
    context: Dict[str, Any] | None = None,
    *,
    actor: str,
) -> None:
    """Put a revision-requested row back to PENDING with the requester's changes.

    The caller must hold the row locked: this writes by primary key.
    """
    if approval.status != ApprovalStatus.REVISION_REQUESTED.value:
        raise ApprovalTransitionRefused(f"Cannot resubmit: status is {approval.status}, expected revision_requested")
    asked_at = approval.decided_at.isoformat() if approval.decided_at else "an unrecorded time"
    note = f" Revision was requested by {approval.decided_by_user} at {asked_at}."
    note += _replaced_digests(approval, description, context)
    record_approval_transition(session, approval.id, approval.status, ApprovalStatus.PENDING.value, actor, note)
    approval.status = ApprovalStatus.PENDING.value
    approval.decided_by_user = None
    approval.decided_at = None
    if description is not None:
        approval.description = description
    if context is not None:
        approval.context = context
        if approval.source:
            approval.payload_hash = payload_hash_of(context)


def approval_context_stamp_statement(approval_id: uuid.UUID, key: str, value: str, *conditions: Any) -> Update:
    """The one UPDATE that ADDS ``context[key]``: it matches no row that already has the key.

    So a stamp ("consumed", "outcome") is written once and never overwritten. *conditions* narrow
    which approval may be stamped.
    """
    return (
        update(Approval)
        .where(Approval.id == approval_id, *conditions, Approval.context[key].astext.is_(None))
        .values(context=Approval.context.concat(literal({key: value}, JSONB)))
    )
