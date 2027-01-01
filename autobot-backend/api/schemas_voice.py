# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Response models of the voice routes (#24405, #20113)."""

from pydantic import BaseModel


class VoiceLimitsResponse(BaseModel):
    """Response for GET /voice/limits."""

    max_text_chars: int


class VoiceTranscribeResponse(BaseModel):
    """Response for POST /voice/transcribe."""

    text: str
    language: str
    confidence: float
    #: A voice turn's language and where it came from (#20113); absent for any other request.
    turn_language: str | None = None
    turn_language_source: str | None = None
    turn_language_heard: str | None = None
