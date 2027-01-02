# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Per-action approver role for the approval gates' approve route (#20046, owner ruling 2026-11-06)."""

from fastapi import HTTPException, status

from autobot_shared.auth.permissions import is_admin_role
from autobot_shared.principal import resolve_audit_actor_id
from services.approval_execution import action_needs_elevated_approver
from services.audit.taxonomy import AuditAction
from services.audit_logger import audit_log


def may_approve_action(approval, current_user: dict) -> bool:
    """Whether this user's role may approve the request's action; writes nothing."""
    action = (approval.context or {}).get("action")
    return not action_needs_elevated_approver(action) or is_admin_role(current_user.get("role"))


async def require_action_approver_role(approval, current_user: dict) -> None:
    """403 and audit a non-admin approving an admin-only action (#20046), in addition to the human check."""
    if may_approve_action(approval, current_user):
        return
    action = (approval.context or {}).get("action")
    await audit_log(
        AuditAction.APPROVAL_APPROVE,
        result="denied",
        durable=True,
        user_id=resolve_audit_actor_id(current_user),
        resource=f"approval:{approval.id}",
        details={"reason": "admin role required for this action", "action": action},
    )
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="approving this action requires the admin role")
