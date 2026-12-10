# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Filing a converted plan's AI-line proposals, after the conversion is committed (#19936).

A proposal files an approval in the approvals store's own session, so it cannot join the conversion's
transaction. It therefore runs only once the rows and ``converted`` are durable: a rollback can never leave a
proposal behind. A failure is recorded on the proposal and logged, never raised; a filed one is skipped, so
running this again files only what is still missing.
"""

from __future__ import annotations

import uuid
from typing import List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.ai_lines import SCOPE_COMPANY, AiLine, LineScope
from autobot_shared.logging_manager import get_logger
from models.approval import Approval, ApprovalStatus
from services.ai_line_change_proposal import propose_line_change

from .plan_types import AiLineProposal, ProposalOutcome

logger = get_logger(__name__)

#: A filed or declined proposal is never filed again; a new revision of the plan is the way forward (#19937).
_SETTLED = (ProposalOutcome.FILED, ProposalOutcome.DECLINED)
#: Statuses of a request that ended without the line changing: turned down, sent back, withdrawn or expired.
_DECLINED = (
    ApprovalStatus.REJECTED.value,
    ApprovalStatus.REVISION_REQUESTED.value,
    ApprovalStatus.WITHDRAWN.value,
    ApprovalStatus.EXPIRED.value,
)


def _outcome_of(status: str, current: ProposalOutcome) -> ProposalOutcome:
    """The outcome a request's status means; a status that is none of these leaves *current* standing."""
    if status in _DECLINED:
        return ProposalOutcome.DECLINED
    if status in (ApprovalStatus.PENDING.value, ApprovalStatus.APPROVED.value):
        return ProposalOutcome.FILED
    return current


def _parse_ids(held: dict) -> List[uuid.UUID]:
    """The held approval ids that parse; a malformed stored id is skipped and its outcome left as it is."""
    ids = []
    for raw in held:
        try:
            ids.append(uuid.UUID(raw))
        except ValueError:
            logger.warning("workflow_plan.ai_line_bad_approval_id approval_id=%r", raw)
    return ids


async def refresh_outcomes(session: AsyncSession, company_id: uuid.UUID, proposals: List[AiLineProposal]) -> None:
    """Set each filed or declined proposal's outcome from its request's current status (#20240).

    The request is the system of record: a person may reject a request the plan recorded as ``filed`` while it
    was pending. Run on every read and before a retry, so the stored outcome is never what a reader sees stale.
    """
    held = {p.approval_id: p for p in proposals if p.approval_id and p.outcome in _SETTLED}
    if not held:
        return
    ids = _parse_ids(held)
    if not ids:
        return
    stmt = select(Approval.id, Approval.status).where(Approval.id.in_(ids), Approval.company_id == company_id)
    rows = (await session.execute(stmt)).all()
    for approval_id, status in rows:
        prop = held[str(approval_id)]
        prop.outcome = _outcome_of(status, prop.outcome)


async def file_proposals(
    session: AsyncSession,
    company_id: uuid.UUID,
    plan_key: str,
    revision: int,
    proposals: List[AiLineProposal],
    actor: Optional[uuid.UUID],
) -> None:
    """Update each not-yet-filed proposal in place with its outcome.

    The request's identity is the plan revision, so a retry after a person decided it finds that request
    and records it, rather than filing a second one (#20115). An approved or pending request is ``filed``; a
    rejected one, or one sent back for revision, is ``declined`` and keeps its approval id. That is the
    request's status judged by the plan's identity, not by the line's current state: the line may have been
    changed since by someone else.
    """
    await refresh_outcomes(session, company_id, proposals)
    for prop in proposals:
        if prop.outcome in _SETTLED:
            continue
        try:
            approval = await propose_line_change(
                scope=LineScope(SCOPE_COMPANY, company_id),
                key=prop.tool_action,
                line=AiLine(prop.line),
                requested_by=str(actor),
                reason=f"Workflow plan {plan_key!r}, sub-step {prop.sub_step_key!r}",
                plan_ref=f"workflow-plan:{plan_key}:{revision}",
                legacy_plan_refs=(f"workflow-plan:{plan_key}",) if revision == 1 else (),
            )
        except Exception as exc:  # noqa: BLE001 -- recorded on the proposal and logged; the conversion stands
            prop.outcome, prop.approval_id, prop.error = ProposalOutcome.FAILED, None, type(exc).__name__
            logger.warning("workflow_plan.ai_line_failed plan=%s action=%s", plan_key, prop.tool_action, exc_info=True)
            continue
        declined = approval.status in _DECLINED
        prop.outcome = ProposalOutcome.DECLINED if declined else ProposalOutcome.FILED
        prop.approval_id, prop.error = str(approval.id), None
        logger.info("workflow_plan.ai_line_proposed plan=%s action=%s line=%s", plan_key, prop.tool_action, prop.line)
