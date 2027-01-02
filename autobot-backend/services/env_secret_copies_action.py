# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Executes an APPROVED proposal to remove stored copies of environment-supplied secrets (#23716, #17038).

The proposal (``api/settings_env_copies.py``) is an ordinary approval gate, holding file and key names only::

    {"action": "env_secret_copy_removal", "scope": "config_files", "copies": [{"file": "...", "key": "..."}]}

At execution both files are read again: only an approved key whose stored value still equals the environment's is
removed. Rotating the secret is a manual step this action neither performs nor tracks.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, List, Set

from autobot_shared.async_compat import finish_through_cancel
from models.approval import ApprovalComment, ApprovalStatus
from services.approval_execution import ActionRefused, note_not_done, register_post_approval_action, verified_decider
from services.audit.outcome import FAILED, SUCCESS, record_control_attempt, record_control_outcome
from services.audit.taxonomy import AuditAction
from services.env_secret_copies import EnvSecretCopy, PartialRemoval, remove_copies

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from models.approval import Approval

ACTION = "env_secret_copy_removal"
#: The production module that PROPOSES this action (#17315).
PROPOSED_BY = "api.settings_env_copies"
RESOURCE = "config_files"


def _approved_copies(approval: "Approval") -> Set[EnvSecretCopy]:
    copies = (approval.context or {}).get("copies")
    if not copies:
        raise ValueError(f"approval {approval.id} names no copies in its action context")
    return {EnvSecretCopy(str(copy["file"]), str(copy["key"])) for copy in copies}


def _names(copies: List[EnvSecretCopy]) -> str:
    return ", ".join(f"{copy.file}: {copy.key}" for copy in copies) or "none"


def _details(approval_id: str, removed: List[EnvSecretCopy]) -> dict:
    return {"approval_id": approval_id, "removed": [f"{copy.file}:{copy.key}" for copy in removed]}


def _summary(removed: List[EnvSecretCopy], approved: Set[EnvSecretCopy]) -> str:
    left = sorted(approved - set(removed))
    return (
        f"Removed stored secret copies: {_names(removed)}. Not removed, no longer matching: {_names(left)}. "
        "Rotating the secret is a manual step and is NOT done by this action."
    )


async def _remove(attempt, approved: Set[EnvSecretCopy], approval_id: str) -> List[EnvSecretCopy]:
    """Remove in a worker thread; a failure gets its outcome row, naming what was already removed, then is raised."""
    task = asyncio.ensure_future(asyncio.to_thread(remove_copies, approved))
    try:
        return await finish_through_cancel(task, name="env secret copy removal")
    except PartialRemoval as exc:
        await record_control_outcome(attempt, FAILED, exc.reason, _details(approval_id, exc.removed))
        raise
    except Exception as exc:
        await record_control_outcome(attempt, FAILED, type(exc).__name__, _details(approval_id, []))
        raise


async def execute_env_secret_copy_removal(approval: "Approval", session: "AsyncSession") -> None:
    """Remove the approved copies that still match, audit it, and say on the approval what happened."""
    approver = verified_decider(approval)
    if approver is None or approval.status != ApprovalStatus.APPROVED.value:
        raise ActionRefused(f"approval {approval.id} is not an approved decision; nothing was removed")
    approved = _approved_copies(approval)
    approval_id = str(approval.id)
    attempt = await record_control_attempt(
        AuditAction.ENV_COPY_REMOVAL_EXECUTE.value,
        user_id=str(approver),
        resource=RESOURCE,
        details={"approval_id": approval_id},
    )
    if attempt is None:
        raise RuntimeError("the attempt audit row could not be written; nothing was removed")
    removed = await _remove(attempt, approved, approval_id)
    if approved - set(removed):
        note_not_done(approval)
    await record_control_outcome(attempt, SUCCESS, None, _details(approval_id, removed))
    session.add(
        ApprovalComment(
            approval_id=approval.id, author="system", author_type="system", body=_summary(removed, approved)
        )
    )
    await session.commit()


def register_env_secret_copy_removal_action() -> None:
    """Idempotent. Server-only and admin-only: the proposal is the proposer's to build, never a caller's."""
    register_post_approval_action(
        ACTION,
        execute_env_secret_copy_removal,
        proposed_by=PROPOSED_BY,
        server_only=True,
        admin_only=True,
    )


__all__ = ["ACTION", "PROPOSED_BY", "execute_env_secret_copy_removal", "register_env_secret_copy_removal_action"]
