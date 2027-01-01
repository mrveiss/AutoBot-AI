# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Response schema for the realtime voice session list (#18451)."""

from typing import Literal

from pydantic import BaseModel


class SessionEndReasonResponse(BaseModel):
    """Why the server ended the caller's own call (#24418); None when that is not known."""

    reason: Literal["duration_cap"] | None = None


class RealtimeSessionSummary(BaseModel):
    session_id: str
    user_id: str | None
    model: str
    started_at: str
    ended_at: str | None
    duration_s: float
    audio_in_s: float
    audio_out_s: float
    input_tokens: int
    output_tokens: int
    tool_calls: int
    estimated_cost_usd: float | None  # None: unknown, never zero (#16326)
    disconnect_reason: str
