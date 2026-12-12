# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An approved move of SLM secrets into the SLM's own vault is applied by the SLM (#22630, #17038).

The SLM proposes it, naming the keys (one approval covers N) and never a value. This backend never holds the
secrets and cannot reach the SLM's store, so approving changes nothing here: the SLM claims the approval
(verified a human decided it, and spent once) when an admin runs the migration, copies the value inside its own service,
and reports the outcome. Approving records that the copy waits for that run.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from autobot_shared.slm_credential_actions import SLM_SECRET_MIGRATE
from models.approval import ApprovalComment
from services.approval_execution import register_post_approval_action

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from models.approval import Approval

#: The production module that PROPOSES this action (#17315).
PROPOSED_BY = "api.internal_slm_credential_proposals"


async def execute_secret_migrate(approval: "Approval", session: "AsyncSession") -> None:
    """Record that the approved move waits for the SLM admin's migration run; the SLM applies and reports it."""
    count = len((approval.context or {}).get("keys") or [])
    body = (
        f"Approved. {count} SLM secret(s) are copied into the SLM vault when an SLM admin runs the migration; "
        "the SLM claims this approval first and records the result here."
    )
    session.add(ApprovalComment(approval_id=approval.id, author="system", author_type="system", body=body))
    await session.commit()


def register_secret_migrate_action() -> None:
    """Idempotent: re-registering just replaces the same key with an equal handler."""
    register_post_approval_action(
        SLM_SECRET_MIGRATE.name,
        execute_secret_migrate,
        proposed_by=PROPOSED_BY,
        server_only=True,
        admin_only=True,
    )


__all__ = ["PROPOSED_BY", "execute_secret_migrate", "register_secret_migrate_action"]
