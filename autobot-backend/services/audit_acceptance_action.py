# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Accepting known findings of the audit chain, once a human approves (#23983, #17038).

``api.audit`` proposes with the open findings of a verification. On approval this verifies again and records
the acceptance only when every proposed finding is still there in the same state; otherwise it accepts nothing.
It adds one ``audit_chain_anchors`` row and the audit record of the outcome; no stored audit row is changed.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from autobot_shared.audit_chain_writer import chain_key
from services.approval_execution import ActionRefused, register_post_approval_action, verified_decider
from services.approval_four_eyes import is_self_approval
from services.audit import acceptance, integrity
from services.audit.taxonomy import AuditAction
from services.kb_cleanup_proposals import record_cleanup_outcome, require_context
from user_management.database import db_session_context

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from models.approval import Approval

#: The ``context["action"]`` value a proposal names to route here.
ACTION = "audit_findings_accept"
#: The production module that PROPOSES this action (#17315).
PROPOSED_BY = "api.audit"
RESOURCE = "audit_chain"
#: ``context["scope"]``: one proposal for the chain is pending at a time.
SCOPE = "audit_chain"


def describe(records: list[dict[str, Any]], reason: str, not_acceptable: int) -> str:
    """What the approver reads: the reason and every finding the approval would accept."""
    lines = [f"- {item['kind']} at {item['seq']}: {item['detail']}" for item in records]
    rest = f"\n{not_acceptable} other open finding(s) cannot be accepted and stay open." if not_acceptable else ""
    return (
        f"Reason given: {reason}\n\nApproving accepts these audit chain findings. Later verifications list them "
        "as accepted and no longer fail on them. No audit record is changed. Do not approve a change that "
        "nobody can explain.\n" + "\n".join(lines) + rest
    )


def _refusal(report: integrity.IntegrityReport, proposed: list[dict[str, Any]]) -> str | None:
    """Why the proposal cannot be taken as it was approved, or None."""
    if report.acceptable_total > integrity.MAX_ACCEPTABLE_FINDINGS:
        return "there are now more open findings than one acceptance can hold; nothing was accepted"
    current = {acceptance.identity_of(acceptance.as_record(finding)) for finding in report.acceptable}
    gone = sum(acceptance.identity_of(item) not in current for item in proposed)
    if gone:
        return (
            f"{gone} of {len(proposed)} proposed finding(s) changed or are no longer open; nothing was accepted. "
            "Verify the chain and propose again"
        )
    return None


async def _record(approval: "Approval", report: integrity.IntegrityReport, self_approval: bool) -> None:
    """Add the sealed acceptance row for the proposed findings."""
    findings, reason = require_context(approval, "findings", "reason")
    content = {
        "findings": findings,
        "reason": reason,
        "proposed_by": approval.requested_by_agent,
        "accepted_by": str(verified_decider(approval)),
        "self_approval": self_approval,
        "accepted_at": datetime.now(timezone.utc).isoformat(),
        "approval_id": str(approval.id),
        "head_seq": report.head_seq,
        "head_hash": report.head_hash,
    }
    key, kid = chain_key()
    async with db_session_context() as session:
        await acceptance.add(session, content, key, kid, report.pre_chain_count)


async def _review(approval: "Approval", session: "AsyncSession") -> bool:
    """Four eyes: a second admin decides unless the proposer is the only one (True flags that self-approval)."""
    return await is_self_approval(approval, session, what="accepting audit findings")


async def execute_audit_findings_accept(approval: "Approval", session: "AsyncSession") -> None:
    """Verify again, then accept exactly what was proposed, or nothing."""
    proposed, reason = require_context(approval, "findings", "reason")
    self_approval = await _review(approval, session)
    refusal = _refusal(report := await integrity.verify_chain(), proposed)
    if refusal is None:
        await _record(approval, report, self_approval)
    await record_cleanup_outcome(
        approval,
        session,
        operation=AuditAction.AUDIT_FINDINGS_ACCEPTED.value,
        done=refusal is None,
        resource=RESOURCE,
        summary=f"Acceptance of {len(proposed)} audit chain finding(s)",
        reason=refusal or reason,
    )
    if refusal is not None:
        raise ActionRefused(refusal)


def register_audit_findings_accept() -> None:
    """Idempotent. Server-only and admin-decided: an acceptance silences an audit alarm."""
    register_post_approval_action(
        ACTION,
        execute_audit_findings_accept,
        proposed_by=PROPOSED_BY,
        server_only=True,
        admin_only=True,
        review=_review,
    )
