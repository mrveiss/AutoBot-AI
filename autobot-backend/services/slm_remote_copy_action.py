# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An approved "forget the possible main-vault copy" of a deleted SLM secret is recorded, never applied (#23199).

The SLM deleted a secret while it could not reach this backend's System vault, so an earlier copy may survive
there. It proposes, naming the key and never a value, that a human acknowledges it (option B). Approving
deletes nothing (#17038): it records, on the approval's durable trail, which possible copies are to be removed
from a node that can reach that vault.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from autobot_shared.slm_credential_actions import SLM_SECRET_REMOTE_COPY_REMOVE
from models.approval import ApprovalComment
from services.approval_execution import register_post_approval_action

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from models.approval import Approval

#: The production module that PROPOSES this action (#17315).
PROPOSED_BY = "api.internal_slm_credential_proposals"


async def execute_remote_copy_remove(approval: "Approval", session: "AsyncSession") -> None:
    """Record the possible main-vault copies the approver acknowledged; nothing is deleted here."""
    keys = sorted((approval.context or {}).get("keys") or [])
    body = (
        f"Approved. A main-vault copy may remain for: {', '.join(keys)}. Remove it from a node that can reach "
        "the main backend's System vault; approving deleted nothing."
    )
    session.add(ApprovalComment(approval_id=approval.id, author="system", author_type="system", body=body))
    await session.commit()


def register_remote_copy_remove_action() -> None:
    """Idempotent: re-registering just replaces the same key with an equal handler."""
    register_post_approval_action(
        SLM_SECRET_REMOTE_COPY_REMOVE.name,
        execute_remote_copy_remove,
        proposed_by=PROPOSED_BY,
        server_only=True,
        admin_only=True,
    )


__all__ = ["PROPOSED_BY", "execute_remote_copy_remove", "register_remote_copy_remove_action"]
