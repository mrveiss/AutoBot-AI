# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Admin API: preview and PROPOSE stripping legacy OAuth app credentials from user bundles (#13630).

Endpoints:
    GET  /api/admin/oauth-bundle-strip           dry run -- counts per provider, no values, writes nothing
    POST /api/admin/oauth-bundle-strip/requests  PROPOSE the strip -- creates a PENDING approval

Neither route rewrites a credential. The POST only creates an approval-gate
request (#17038): nothing runs until a human approves it in the Approvals inbox,
and it is never auto-approved. The executor lives in
``services.oauth_bundle_strip_action``.
"""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from api.schemas_oauth_bundle_strip import (
    OAuthBundleStripPreviewResponse,
    OAuthBundleStripRequest,
    OAuthBundleStripRequestResponse,
)
from api.user_management.dependencies import get_db_session
from auth_middleware import check_admin_permission, get_current_user
from autobot_shared.principal import require_audit_actor_id
from models.approval import Approval, ApprovalStatus, ApprovalType
from services import oauth_bundle_strip
from services.approval_gate_service import ApprovalGateService
from services.kb_approved_delete import pending_approval, the_only_proposer
from services.oauth_bundle_strip_action import ACTION as OAUTH_BUNDLE_STRIP
from services.oauth_bundle_strip_action import register_strip_action
from services.secrets_service import get_secrets_service

router = APIRouter(prefix="/admin", dependencies=[Depends(check_admin_permission)])

# Registered at this router's import time so the executor exists before any approve().
register_strip_action()


@router.get("/oauth-bundle-strip", response_model=OAuthBundleStripPreviewResponse)
async def preview_oauth_bundle_strip(current_user: dict = Depends(get_current_user)):
    """Dry run: how many bundles per provider would be stripped, skipped or are already clean."""
    report = await oauth_bundle_strip.preview(get_secrets_service(), require_audit_actor_id(current_user))
    return OAuthBundleStripPreviewResponse(outcomes=report.summary(), bundle_ids=report.secret_ids)


def _already_open(approval: Approval) -> str:
    """Why no second proposal is made: which one is open, and what has to happen to it first."""
    if approval.status == ApprovalStatus.PENDING.value:
        return f"This removal already waits for a decision in the Approvals inbox (approval {approval.id})."
    return (
        f"This removal was already proposed and sent back for a revision (approval {approval.id}). "
        "Submit that one again, or reject it first."
    )


@router.post(
    "/oauth-bundle-strip/requests",
    response_model=OAuthBundleStripRequestResponse,
    status_code=status.HTTP_201_CREATED,
)
async def propose_oauth_bundle_strip(
    body: OAuthBundleStripRequest,
    current_user: dict = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> OAuthBundleStripRequestResponse:
    """Propose the strip -- a request, not an execution. ``backup_reference`` is required."""
    requester = require_audit_actor_id(current_user)
    await the_only_proposer(session, OAUTH_BUNDLE_STRIP)
    if (waiting := await pending_approval(session, OAUTH_BUNDLE_STRIP, or_sent_back=True)) is not None:
        # Not reused: the one that waits may name another backup, and the approver decides on that one.
        raise HTTPException(status.HTTP_409_CONFLICT, _already_open(waiting))
    approval = await ApprovalGateService(session).create_approval(
        title="Strip legacy OAuth app credentials from stored user bundles",
        approval_type=ApprovalType.DESTRUCTIVE_ACTION.value,
        description=body.reason or "Proposed from the OAuth bundle strip admin view (#13630).",
        requested_by_agent=requester,
        context={"action": OAUTH_BUNDLE_STRIP, "backup_reference": body.backup_reference},
    )
    return OAuthBundleStripRequestResponse(
        approval_id=str(approval.id), status=approval.status, action=OAUTH_BUNDLE_STRIP
    )
