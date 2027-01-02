# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An approved re-seal of the SLM's SSO provider config is applied by the SLM (#20744, #17038).

The SLM proposes it after a secrets root-key rotation. The config lives in the SLM's database, which this
backend does not hold, so approving changes nothing here: the SLM claims the approval (verified a human
decided it, and spent once) when an admin runs the re-seal, and reports the outcome.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from autobot_shared.slm_credential_actions import SLM_SSO_CONFIG_RESEAL
from models.approval import ApprovalComment
from services.approval_execution import register_post_approval_action

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from models.approval import Approval

#: The production module that PROPOSES this action (#17315).
PROPOSED_BY = "api.internal_slm_credential_proposals"


async def execute_sso_config_reseal(approval: "Approval", session: "AsyncSession") -> None:
    """Record that the approved re-seal waits for the SLM admin's run; the SLM applies and reports it."""
    body = (
        "Approved. The SSO provider credentials are re-sealed when an SLM admin runs the re-seal; the SLM "
        "claims this approval first and records the result here."
    )
    session.add(ApprovalComment(approval_id=approval.id, author="system", author_type="system", body=body))
    await session.commit()


def register_sso_config_reseal_action() -> None:
    """Idempotent: re-registering just replaces the same key with an equal handler."""
    register_post_approval_action(
        SLM_SSO_CONFIG_RESEAL.name,
        execute_sso_config_reseal,
        proposed_by=PROPOSED_BY,
        server_only=True,
        admin_only=True,
    )


__all__ = ["PROPOSED_BY", "execute_sso_config_reseal", "register_sso_config_reseal_action"]
