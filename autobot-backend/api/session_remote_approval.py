# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Register, read and clear where a chat session's approvals are asked remotely (#23307, #14068).

Only the session's owner may change it. Who may answer is never in the request: ``allowed_senders`` is the one Slack
user id ``services.slack_identity`` verified from the owner's own stored Slack user token. No verified identity means
no target is written and approvals stay in-app, the same as a session that was never routed.
"""

from __future__ import annotations

from typing import Dict, Optional

from fastapi import APIRouter, Depends, Request

from api.chat_session_sharing import validate_session_owner
from api.schemas_common import DataResponse
from api.schemas_session_remote_approval import RemoteApprovalData, RemoteApprovalRegister
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.http_refusal import fixed_refusal
from autobot_shared.logging_manager import get_logger
from services.remote_approval_routing import RemoteApprovalRouting, RemoteTarget
from services.slack_identity import verified_slack_identity

logger = get_logger(__name__)

router = APIRouter(tags=["chat-sessions"])

_PLATFORM = "slack"


def _owner_id(ownership: Dict) -> str:
    """The authenticated owner's id; an unidentifiable caller is refused like an outsider."""
    owner_id = (ownership.get("user_data") or {}).get("user_id")
    if not owner_id:
        raise fixed_refusal(403)
    return str(owner_id)


async def _require_own_slack_channel(channel_id: str, *identities: str) -> None:
    """The Gateway session must exist, sit on Slack and belong to the person (their AutoBot or Slack id).

    One refusal for every miss, so an unknown id and someone else's conversation look the same: an approval
    question is never sent into a conversation the owner is not part of.
    """
    from services.gateway.gateway import get_gateway

    gateway_session = await (await get_gateway()).session_manager.get_session(channel_id)
    if gateway_session is None or gateway_session.channel.value != _PLATFORM:
        raise fixed_refusal(404)
    if gateway_session.user_id not in identities:
        raise fixed_refusal(404)


def _data(session_id: str, target: Optional[RemoteTarget]) -> RemoteApprovalData:
    if target is None:
        return RemoteApprovalData(session_id=session_id, registered=False)
    return RemoteApprovalData(
        session_id=session_id, registered=True, platform=target.platform, channel_id=target.channel_id
    )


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
    """Route this session's approvals to a Slack channel; only the verified Slack owner may answer them."""
    owner_id = _owner_id(ownership)
    identity = await verified_slack_identity(owner_id, body.secret_id)
    if identity is None:
        raise fixed_refusal(409)
    await _require_own_slack_channel(body.channel_id, owner_id, identity.user_id)
    target = RemoteTarget(platform=_PLATFORM, channel_id=body.channel_id, allowed_senders=(identity.user_id,))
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
    """Back to in-app approvals only."""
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
    """The current target, if any."""
    _owner_id(ownership)
    target = await RemoteApprovalRouting().target_for(session_id)
    return DataResponse(data=_data(session_id, target), message="OK")
