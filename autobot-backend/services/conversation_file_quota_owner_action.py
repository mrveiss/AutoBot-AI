# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Asks a person before older agent-written files are charged to the owners of their conversations (#21123, #17038).

One request covers all of them. It names each conversation with its owner and how many files it has; the person
who decides sees the totals per owner and a sample. Nothing changes before a yes: a request nobody decides stays
pending, and one that was refused is not raised again. After an approved one, files it left because their
conversation has another owner by now are asked for again, under that owner. The request, its refusal, and the change
with its outcome each leave a durable audit entry.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import TYPE_CHECKING

from autobot_shared.logging_manager import get_logger
from chat_history import ChatHistoryManager
from conversation_file_quota_owner_existing import (
    ApprovedCharge,
    QuotaOwnerPlan,
    agent_files_without_owner,
    charge_to_owners,
    plan_quota_owners,
)
from models.approval import ApprovalComment
from services.approval_execution import note_not_done, register_post_approval_action
from services.audit.outcome import FAILED, SUCCESS, record_control_attempt, record_control_outcome
from services.audit.taxonomy import AuditAction
from services.kb_approved_delete import no_proposal_while, require_approved, the_only_proposer
from services.kb_cleanup_proposals import (
    cleanup_proposal,
    propose_logged,
    record_cleanup_proposed,
    record_cleanup_refused,
    report_missing_outcome,
    require_context,
    standing_contexts,
)
from services.slm_stale_file_texts import human_size

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from models.approval import Approval

logger = get_logger(__name__)

#: The ``context["action"]`` value a proposal names to route to the executor below.
ACTION = "conversation_file_quota_owner_assign"
#: The production module that PROPOSES this action (#17315).
PROPOSED_BY = "services.conversation_file_quota_owner_action"
REQUESTED_BY = "service:conversation-file-quota"
_SERVICE_USER = {"username": REQUESTED_BY, "role": "service", "service": True}
_RESOURCE = "conversation_files"
#: How many owners and how many conversations the description lists; every owner who would be over the limit is listed.
#: The request itself names all conversations.
_MAX_LISTED = 10


def _listed(lines: list[str], always: int = 0) -> str:
    """The first lines, at least *always* of them, and how many more there are."""
    shown = max(_MAX_LISTED, always)
    more = [f"- and {len(lines) - shown} more"] if len(lines) > shown else []
    return "\n".join([*lines[:shown], *more])


def _owner_line(plan: QuotaOwnerPlan, owner: str, added: int) -> str:
    over = " (over the limit then: nothing new can be stored until files are deleted)"
    change = f"{human_size(abs(added))} {'more' if added >= 0 else 'less'}"
    return f"- {owner}: {change}{over if owner in plan.over_quota else ''}"


def _description(plan: QuotaOwnerPlan) -> str:
    over_first = sorted(plan.added_by_owner.most_common(), key=lambda item: item[0] not in plan.over_quota)
    owners = [_owner_line(plan, owner, added) for owner, added in over_first]
    sample = [
        f"- {item.session_id}: {item.files} by {item.writers}, {human_size(item.size)}, charged to {item.owner}"
        for item in plan.conversations
    ]
    left = ""
    if plan.files_left:
        left = f"\n{plan.files_left} files in conversations without a known owner stay as they are."
    return (
        "Agents stored these files before a file had someone to be charged to. They count against the agent's name, "
        "which the agents of all users share, so one user can use up the space of the others. Approving charges "
        "them to the owner of the conversation they are in. The files themselves are not touched.\n\n"
        f"{plan.files} files in {len(plan.conversations)} conversations.{left}\n\n"
        f"Per owner:\n{_listed(owners, always=len(plan.over_quota))}\n\nConversations:\n{_listed(sample)}"
    )


async def _asked_already(db: "AsyncSession") -> bool:
    return bool(await standing_contexts(db, REQUESTED_BY, ACTION))


async def _raise_request(db: "AsyncSession", plan: QuotaOwnerPlan) -> str:
    """The durable audit row first (no row, no request), then the pending request it names."""
    from services.approval_gate_service import ApprovalGateService

    approval_id = uuid.uuid4()
    await record_cleanup_proposed(
        approval_id,
        _SERVICE_USER,
        operation=AuditAction.CONVERSATION_FILE_QUOTA_OWNER_PROPOSED.value,
        resource=_RESOURCE,
    )
    proposal = cleanup_proposal(
        _SERVICE_USER,
        title=f"Charge {plan.files} files written by agents to the owners of their conversations",
        description=_description(plan),
        context={
            "action": ACTION,
            "files": {item.session_id: item.files for item in plan.conversations},
            "owners": {item.session_id: item.owner for item in plan.conversations},
            "sizes": {item.session_id: item.size for item in plan.conversations},
        },
        approval_id=approval_id,
    )
    return str((await ApprovalGateService(db).create_approval(**proposal)).id)


async def propose_quota_owners(manager) -> str | None:
    """Raise a request, if there is something to charge and none waits or was refused; its id, or None."""
    if not await agent_files_without_owner(manager):
        return None
    from user_management.database import get_async_session_factory

    async with get_async_session_factory()() as db:
        await the_only_proposer(db, ACTION)  # an approved request that is running holds this too
        if await _asked_already(db):
            return None
        rows = await agent_files_without_owner(manager)  # again: a run that just ended has changed them
        plan = await plan_quota_owners(manager, rows, await asyncio.to_thread(ChatHistoryManager))
        if not plan.conversations:
            return None
        logger.info("Quota owners: %d agent files have an owner, %d have none", plan.files, plan.files_left)
        return await _raise_request(db, plan)


async def propose_quota_owners_logged(manager) -> None:
    """For a caller that must not fail on it: a failure is logged at error, the rows stay."""
    await propose_logged(propose_quota_owners(manager), "the quota owner proposal", "rows")


async def _charge_audited(
    approval: "Approval", session: "AsyncSession", approved: dict[str, ApprovedCharge]
) -> tuple[int, int]:
    """The ``attempted`` row, then the change, then its outcome; no committed row, no change (#22130)."""
    from conversation_file_manager import get_conversation_file_manager

    attempt = await record_control_attempt(
        AuditAction.CONVERSATION_FILE_QUOTA_OWNER_ASSIGN.value,
        user_id=approval.decided_by_user,
        resource=_RESOURCE,
        details={
            "approval_id": str(approval.id),
            "conversations": len(approved),
            "files": sum(item.files for item in approved.values()),
        },
    )
    if attempt is None:
        raise RuntimeError(f"the audit entry for approval {approval.id} could not be written; nothing was changed")
    try:
        chats = await asyncio.to_thread(ChatHistoryManager)
        changed, conversations = await charge_to_owners(await get_conversation_file_manager(), chats, approved)
    except BaseException as exc:  # a cancelled change is an outcome too; the error that raised stays the one raised
        if not await record_control_outcome(attempt, FAILED, type(exc).__name__):
            await report_missing_outcome(approval, session, _RESOURCE)
        raise
    if not await record_control_outcome(attempt, SUCCESS, details={"changed": changed}):
        await report_missing_outcome(approval, session, _RESOURCE)
    return changed, conversations


async def execute_quota_owner_assign(approval: "Approval", session: "AsyncSession") -> None:
    """Charge the files of the approved conversations, except where the owner is not the approved one any more."""
    require_approved(approval, ACTION, "charging files to an owner")
    owners, files, sizes = require_context(approval, "owners", "files", "sizes")
    approved = {sid: ApprovedCharge(owner, files[sid], sizes[sid]) for sid, owner in owners.items()}
    async with no_proposal_while(ACTION):
        changed, conversations = await _charge_audited(approval, session, approved)
    body = f"{changed} files in {conversations} conversations are charged to the owners of the conversations now."
    if left := len(owners) - conversations:
        note_not_done(approval)
        body += (
            f" {left} conversations stay as they are: their owner is not the approved one any more, "
            "or could not be checked."
        )
    session.add(ApprovalComment(approval_id=approval.id, author="system", author_type="system", body=body))
    await session.commit()


async def record_quota_owner_refusal(approval: "Approval", _session: "AsyncSession") -> None:
    """The durable audit entry of a request that ended without a yes; every row stays as it is."""
    await record_cleanup_refused(
        approval, operation=AuditAction.CONVERSATION_FILE_QUOTA_OWNER_ASSIGN.value, resource=_RESOURCE
    )


def register_quota_owner_assign() -> None:
    """Idempotent; ``api.approval_gates`` calls it, so that the executor is there before anyone can decide.

    Server-only and admin-decided: this approves rewriting what stored files are charged to.
    """
    register_post_approval_action(
        ACTION,
        execute_quota_owner_assign,
        proposed_by=PROPOSED_BY,
        server_only=True,
        admin_only=True,
        on_declined=record_quota_owner_refusal,
    )
