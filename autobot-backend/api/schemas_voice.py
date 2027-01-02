# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Response models of the speech-output routes (#24405)."""

from pydantic import BaseModel


class VoiceLimitsResponse(BaseModel):
    """Response for GET /voice/limits."""

    max_text_chars: int
