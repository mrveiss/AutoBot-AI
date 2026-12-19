# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Register, read and clear where a chat session's approvals are asked remotely (#23307, #14068).

Only the session's owner may change it. Who may answer is never in the request: ``allowed_senders`` is the one Slack
user id ``services.slack_identity`` verified from the owner's own stored Slack user token. No verified identity means
no target is written: the session behaves as one that was never routed (asked in the app, and in Slack only for the
approvers in the server settings, if any).
"""

from __future__ import annotations

import asyncio
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request

from api.chat_session_sharing import validate_session_owner
from api.schemas_common import DataResponse
from api.schemas_session_remote_approval import (
    ANSWER_AUTHORITY,
    RemoteApprovalAccount,
    RemoteApprovalAccounts,
    RemoteApprovalData,
    RemoteApprovalRegister,
)
from auth_middleware import get_current_user
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.http_refusal import fixed_refusal
from autobot_shared.logging_manager import get_logger
from services.remote_approval_routing import SLACK_PLATFORM, RemoteApprovalRouting, RemoteTarget
from services.remote_target_verification import TargetVerdict
from services.secret_binding import is_slack_user_token_name
from services.secrets_service import get_secrets_service
from services.slack_identity import SlackIdentity, SlackUnavailable, confirm_slack_identity

logger = get_logger(__name__)

router = APIRouter(tags=["chat-sessions"])

_PLATFORM = SLACK_PLATFORM  # one home for the value: services.remote_approval_routing
#: The one wording for every refusal to verify (no such secret, not yours, bot, revoked, rotating token): it names
#: the accepted token kind and nothing about whether a secret exists for anyone else.
_UNVERIFIED_DETAIL = "Only a Slack user token (xoxp-) from your own secrets is accepted"
#: Slack, the secret store or the cache could not be asked. Retryable, and says nothing about the secret.
_UNAVAILABLE_DETAIL = "Slack could not be reached; try again"


#: Ownership reasons that mean nothing was checked: the caller may be the synthetic dev user, so no person is proven.
_UNPROVEN_OWNERSHIP_REASONS = frozenset({"auth_disabled", "enforcement_disabled"})


def _owner_id(ownership: Dict) -> str:
    """The authenticated owner's id; an unidentifiable or unproven caller is refused like an outsider.

    With auth or ownership enforcement disabled the "owner" is a synthetic default user, never a person who proved
    anything, so no remote target may be written or changed in those modes.
    """
    user_data = ownership.get("user_data") or {}
    if ownership.get("reason") in _UNPROVEN_OWNERSHIP_REASONS or user_data.get("auth_disabled"):
        raise fixed_refusal(403)
    owner_id = user_data.get("user_id")
    if not owner_id:
        raise fixed_refusal(403)
    return str(owner_id)


def _data(
    session_id: str, target: Optional[RemoteTarget], unverified: bool = False, revoked: bool = False
) -> RemoteApprovalData:
    if target is None:
        return RemoteApprovalData(session_id=session_id, registered=False, unverified=unverified, revoked=revoked)
    return RemoteApprovalData(
        session_id=session_id,
        registered=True,
        platform=target.platform,
        channel_id=None if target.platform == _PLATFORM else target.channel_id,  # a Slack target has no channel
        answer_authority=ANSWER_AUTHORITY,
    )


def _verified_target(body: RemoteApprovalRegister, owner_id: str, identity: SlackIdentity) -> RemoteTarget:
    """The target bound to the secret and the verified identity; the request names no sender."""
    return RemoteTarget(
        platform=_PLATFORM,
        allowed_senders=(identity.user_id,),
        bound_secret_id=body.secret_id,
        bound_owner_id=owner_id,
        bound_version=identity.secret_version,
    )


def _own_secret_choices(owner_id: str) -> List[RemoteApprovalAccount]:
    """Id, name and creation time of *owner_id*'s own Slack user-token entries; metadata only, nobody else's."""
    rows = get_secrets_service().list_secrets()
    return [
        RemoteApprovalAccount(
            id=str(row["id"]), name=str(row.get("name") or row["id"]), created_at=row.get("created_at") or None
        )
        for row in rows
        if row.get("created_by") == owner_id and row.get("id") and is_slack_user_token_name(row.get("name"))
    ]


@router.get("/chat/remote-approval/accounts", response_model=DataResponse[RemoteApprovalAccounts])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="list_remote_approval_accounts",
    error_code_prefix="CHAT_SESSIONS",
)
async def list_remote_approval_accounts(request: Request, user: Dict = Depends(get_current_user)):
    """The caller's own secrets the Slack account picker may offer (id and name only).

    Open to any authenticated user but scoped to the caller: the owner identity is resolved by ``_owner_id`` exactly
    as the registration route resolves it, so an unauthenticated, synthetic dev or unidentifiable caller is refused.
    """
    # No session is evaluated here, so there is no ownership reason to check: only the identity half applies.
    owner_id = _owner_id({"user_data": user})
    accounts = await asyncio.to_thread(_own_secret_choices, owner_id)
    return DataResponse(data=RemoteApprovalAccounts(accounts=accounts), message="OK")


@router.put("/chat/sessions/{session_id}/remote-approval", response_model=DataResponse[RemoteApprovalData])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="register_session_remote_approval",
    error_code_prefix="CHAT_SESSIONS",
)
async def register_remote_approval(
    session_id: str,
    body: RemoteApprovalRegister,
    request: Request,
    ownership: Dict = Depends(validate_session_owner),
):
    """Register where this session's approvals are asked remotely.

    The body names no channel and no sender: approvals go to the server's Slack approvals channel, and the answer
    authority comes only from the verified Slack identity of the owner's own stored user token. The target is bound
    to that secret and stops holding when the secret is deleted or rotated.
    """
    owner_id = _owner_id(ownership)
    try:
        identity = await confirm_slack_identity(owner_id, body.secret_id)
    except SlackUnavailable:
        raise HTTPException(status_code=503, detail=_UNAVAILABLE_DETAIL) from None
    if identity is None:
        raise HTTPException(status_code=409, detail=_UNVERIFIED_DETAIL)
    target = _verified_target(body, owner_id, identity)
    if not await RemoteApprovalRouting().set_remote(session_id, target):
        raise fixed_refusal(503)
    logger.info("Remote approval target registered for session %s on %s", session_id, _PLATFORM)
    return DataResponse(data=_data(session_id, target), message="Remote approval target registered")


@router.delete("/chat/sessions/{session_id}/remote-approval", response_model=DataResponse[RemoteApprovalData])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="clear_session_remote_approval",
    error_code_prefix="CHAT_SESSIONS",
)
async def clear_remote_approval(
    session_id: str,
    request: Request,
    ownership: Dict = Depends(validate_session_owner),
):
    """Remove this session's own target; it falls back to the server-configured Slack approvers, if any."""
    _owner_id(ownership)
    if not await RemoteApprovalRouting().set_remote(session_id, None):
        raise fixed_refusal(503)
    return DataResponse(data=_data(session_id, None), message="Remote approval target cleared")


@router.get("/chat/sessions/{session_id}/remote-approval", response_model=DataResponse[RemoteApprovalData])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_session_remote_approval",
    error_code_prefix="CHAT_SESSIONS",
)
async def get_remote_approval(
    session_id: str,
    request: Request,
    ownership: Dict = Depends(validate_session_owner),
):
    """The current target, if any.

    ``unverified``: one is stored but could not be confirmed just now. ``revoked``: it was dropped because what backed
    it was lost; registering again clears that.
    """
    _owner_id(ownership)
    state = await RemoteApprovalRouting().target_state(session_id)
    data = _data(session_id, state.target, state.verdict is TargetVerdict.UNKNOWN, state.verdict is TargetVerdict.DROP)
    return DataResponse(data=data, message="OK")
