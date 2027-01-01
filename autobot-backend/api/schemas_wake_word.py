# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Request and response models of ``POST /api/wake_word/check`` (``api/wake_word.py``)."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field


class WakeWordCheckRequest(BaseModel):
    """Request to check text for wake word"""

    # A whole spoken turn of the hands-free mode (#20976), which may run for minutes.
    text: str = Field(..., max_length=10000, description="Text to check for wake word")
    confidence: float = Field(default=1.0, ge=0.0, le=1.0, description="Recognition confidence")


class WakeWordCheckResponse(BaseModel):
    """Response for wake word check: whether the text matched, and the confidence only (#16247 ruling).

    A signed-in person also gets ``enabled`` and, on a match, ``command`` (#20976); an anonymous caller does not.
    """

    detected: bool
    confidence: float = 0.0
    #: The wake word is switched on for the installation.
    enabled: Optional[bool] = None
    #: What the text says after the wake word; '' when it was said alone.
    command: Optional[str] = None
