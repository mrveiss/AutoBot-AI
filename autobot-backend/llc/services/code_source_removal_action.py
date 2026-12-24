# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Executes an APPROVED retry of stuck code-source removals (#22642, #17038).

``code_source_removal.propose_stuck`` files the proposal. Approving it puts the entries it listed back in
the outbox with a fresh attempt budget, so the next sweep removes them. Nothing is deleted here. A rejected
proposal needs no handler: the proposer reads rejected proposals and leaves their entries alone.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import sqlalchemy as sa

from llc.models.code_source_removal import LLCCodeSourceRemoval as Entry
from llc.services.code_source_removal import ACTION, PROPOSAL_REQUESTER
from models.approval import ApprovalComment, ApprovalStatus
from services.approval_execution import ActionRefused, register_post_approval_action
from services.audit.taxonomy import AuditAction
from services.audit_logger import audit_log

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from models.approval import Approval

PROPOSED_BY = "llc.services.code_source_removal"


def _listed_ids(approval: "Approval") -> list[uuid.UUID]:
    """The entry ids of a proposal this module's proposer filed; anything else is refused."""
    if (
        approval.status != ApprovalStatus.APPROVED.value
        or approval.company_id is None
        or approval.requested_by_agent != PROPOSAL_REQUESTER
    ):
        raise ActionRefused("not an approved code-source removal proposal")
    listed = (approval.context or {}).get("removal_ids") or []
    if not listed:
        raise ValueError(f"approval {approval.id} lists no removal entries")
    return [uuid.UUID(str(entry_id)) for entry_id in listed]


async def execute_removal_retry(approval: "Approval", session: "AsyncSession") -> None:
    """Reset the listed stuck entries of the approval's own company so the sweep attempts them again."""
    result = await session.execute(
        sa.update(Entry)
        .where(
            Entry.id.in_(_listed_ids(approval)), Entry.company_id == approval.company_id, Entry.stuck_at.is_not(None)
        )
        .values(stuck_at=None, attempts=0, last_attempt_at=None)
    )
    body = f"{result.rowcount} code source removal(s) queued for another attempt"
    session.add(ApprovalComment(approval_id=approval.id, author="system", author_type="system", body=body))
    await session.commit()
    await audit_log(
        AuditAction.LLC_CODE_SOURCE_REMOVAL_RETRY,
        result="success",
        user_id=approval.decided_by_user,
        resource=str(approval.company_id),
        details={"approval_id": str(approval.id), "requeued": result.rowcount},
    )


def register_removal_retry_action() -> None:
    """Register the handler; called when the LLC approval router loads, before any approve()."""
    register_post_approval_action(ACTION, execute_removal_retry, proposed_by=PROPOSED_BY, server_only=True)
