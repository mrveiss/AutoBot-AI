# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Request and response models of the session remote-approval routes (#23307)."""

from typing import Optional

from pydantic import BaseModel, Field

#: The shape of a stored secret id (and of a channel id on the non-Slack targets the response may still echo).
_ID_PATTERN = r"^[A-Za-z0-9_.:-]{1,128}$"
#: What the response states about who may answer, so a client never presents ``channel_id`` as the audience.
ANSWER_AUTHORITY = "verified Slack identity of the session owner"


class RemoteApprovalRegister(BaseModel):
    """Body of ``PUT /chat/sessions/{session_id}/remote-approval``; there is deliberately no sender or channel field.

    A Slack target carries no channel: approvals go to the server's Slack approvals channel. A ``channel_id`` an older
    client still sends is ignored (pydantic drops unknown fields), never stored.
    """

    secret_id: str = Field(pattern=_ID_PATTERN)


class RemoteApprovalData(BaseModel):
    """data payload of the remote-approval routes."""

    session_id: str
    registered: bool
    #: True when a target is stored but cannot be confirmed right now (an outage); it is not "no target".
    unverified: bool = False
    #: True when the target was dropped because what backed it was lost; a new registration clears it.
    revoked: bool = False
    platform: Optional[str] = None
    channel_id: Optional[str] = None
    answer_authority: Optional[str] = None


class RemoteApprovalAccount(BaseModel):
    """One of the caller's own stored secrets, as a picker entry: its id and display name, never its value."""

    id: str
    name: str
    #: When it was stored: tells apart secrets that share a stored name.
    created_at: Optional[str] = None


class RemoteApprovalAccounts(BaseModel):
    """data payload of ``GET /chat/remote-approval/accounts``: the caller's own secrets only."""

    accounts: list[RemoteApprovalAccount]
