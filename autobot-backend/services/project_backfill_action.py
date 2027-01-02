# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Executes an approved request to give a company's project-less work items a project (#18978, #17038).

Nothing is written until a PERSON approves. The proposer (``services.project_backfill_proposal``) files an
approval whose context names this action and the company; on approval this handler recounts the company's
rows (it never trusts the preview a person looked at) and performs the backfill in
``llc.services.project_backfill``. It REFUSES when the decider is not an owner or admin of that company, or
when the requester decided their own request while the company has two or more owners/admins (four eyes); that
check also runs before the decision commits, so a refused decider leaves the request pending.
A second run finds nothing to do and writes an audit row saying so.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from autobot_shared.logging_manager import get_logger
from llc.services.authz import require_company_admin, require_four_eyes
from llc.services.project_backfill import apply_project_backfill
from models.approval import ApprovalComment, ApprovalStatus
from services.approval_execution import note_not_done, register_post_approval_action, verified_decider
from services.audit_logger import audit_log

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from models.approval import Approval

logger = get_logger(__name__)

ACTION = "llc.project_backfill"
PROPOSED_BY = "services.project_backfill_proposal"


async def _review_decider(approval: "Approval", session: "AsyncSession") -> bool:
    """True for a flagged self-approval; raises when this decider may not decide the backfill."""
    decider = verified_decider(approval)  # the authenticated person's id, never parsed from a username
    await require_company_admin(session, approval.company_id, decider)
    return await require_four_eyes(approval, session, decider, what="a project backfill")


async def execute_project_backfill(approval: "Approval", session: "AsyncSession") -> None:
    """Apply the approved backfill to the approval's company. Raises (recorded by the dispatcher) when it must not.

    The decider check re-runs here, after the commit, so an admin leaving in that window can still leave the row
    approved and unapplied with a comment; that is accepted.
    """
    if approval.status != ApprovalStatus.APPROVED.value or approval.company_id is None:
        raise ValueError("not an approved, company-scoped project backfill")
    self_approval = await _review_decider(approval, session)
    counts = await apply_project_backfill(session, approval.company_id)
    if counts["conflicts"]:
        note_not_done(approval)
    note = " (self-approved)" if self_approval else ""
    body = (
        f"Project backfill: {counts['missing']} item(s) without a project; {counts['from_ancestor']} took an "
        f"ancestor's project, {counts['to_default']} went to the default project{note}; "
        f"{counts['foreign_ancestor_project_skipped']} had an ancestor in another company's project (not used); "
        f"{counts['conflicts']} skipped because a child sits in another project: {counts['conflicting_item_ids']}."
    )
    session.add(ApprovalComment(approval_id=approval.id, author="system", author_type="system", body=body))
    await session.commit()
    await audit_log(
        "llc.project_backfill",
        result="success",
        user_id=approval.decided_by_user,
        resource=str(approval.company_id),
        details={"approval_id": str(approval.id), "self_approval": self_approval, **counts},
    )


def register_project_backfill_action() -> None:
    """Register the handler; called when the approval routers load, before any approve()."""
    register_post_approval_action(
        ACTION, execute_project_backfill, proposed_by=PROPOSED_BY, server_only=True, review=_review_decider
    )
