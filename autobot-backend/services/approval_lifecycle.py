# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one place an approval row is created or changed (#17043).

Both callers of the platform approval service go through here: ``ApprovalGateService`` for unscoped
approvals, and a module for scoped ones. *scope* is an opaque value stored on the row (``company_id``);
this module compares it and never interprets it, and imports no module. What a module does with a
decision (hire an agent, raise a budget) stays in the module, which calls these functions and then
runs its own effects in the same transaction.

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
from models.approval import Approval, ApprovalStatus
from services.approval_record_fields import payload_hash_of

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


class ApprovalTransitionRefused(ValueError):
    """The row is expired, or not in a status the requested transition may start from."""


def is_approval_expired(approval: Approval) -> bool:
    """Whether the row's ``expires_at`` has passed, whether or not a sweeper has marked it yet."""
    return approval.expires_at is not None and approval.expires_at <= now_utc()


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


async def claim_approval_transition(
    session: AsyncSession,
    approval_id: uuid.UUID,
    new_status: ApprovalStatus,
    decided_by: str | None,
    *,
    scope: uuid.UUID | None,
    unexpired_only: bool,
) -> bool:
    """Atomically move a row to *new_status*; True only for the caller that won (#18413).

    One conditional UPDATE keyed on the allowed source statuses, so two concurrent decisions
    cannot both pass: the loser matches no row.
    """
    allowed_from = [src for src, targets in APPROVAL_TRANSITIONS.items() if new_status.value in targets]
    conditions = [Approval.id == approval_id, approval_scope_clause(scope), Approval.status.in_(allowed_from)]
    if unexpired_only:
        conditions.append(approval_unexpired_clause())
    stmt = (
        update(Approval)
        .where(*conditions)
        .values(status=new_status.value, decided_by_user=decided_by, decided_at=now_utc())
        .returning(Approval.id)
    )
    return (await session.execute(stmt)).first() is not None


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
    approval.status = new_status.value
    approval.decided_by_user = decided_by
    approval.decided_at = now_utc()
    await session.flush()


def reopen_approval_for_review(
    approval: Approval, description: str | None = None, context: Dict[str, Any] | None = None
) -> None:
    """Put a revision-requested row back to PENDING with the requester's changes."""
    if approval.status != ApprovalStatus.REVISION_REQUESTED.value:
        raise ApprovalTransitionRefused(f"Cannot resubmit: status is {approval.status}, expected revision_requested")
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
