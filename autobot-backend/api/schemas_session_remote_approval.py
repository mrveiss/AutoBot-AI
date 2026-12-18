# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Request and response models of the session remote-approval routes (#23307)."""

from typing import Optional

from pydantic import BaseModel, Field

#: A Gateway session id (see ``services.remote_approval_sender.gateway_sender``). A destination, never an
#: authorisation input; whether it is the caller's own Slack conversation is checked against the Gateway.
_CHANNEL_ID_PATTERN = r"^[A-Za-z0-9_.:-]{1,128}$"


class RemoteApprovalRegister(BaseModel):
    """Body of ``PUT /chat/sessions/{session_id}/remote-approval``; there is deliberately no sender field."""

    secret_id: str = Field(min_length=1, max_length=128)
    channel_id: str = Field(pattern=_CHANNEL_ID_PATTERN)


class RemoteApprovalData(BaseModel):
    """data payload of the remote-approval routes."""

    session_id: str
    registered: bool
    platform: Optional[str] = None
    channel_id: Optional[str] = None
