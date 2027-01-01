# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Request and response models of ``POST /api/wake_word/check`` (``api/wake_word.py``)."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field

from autobot_shared.env_utils import env_int_clamped

#: The longest text /check takes: a whole spoken turn of the hands-free mode (#20976) may run for minutes.
MAX_CHECK_TEXT_CHARS = env_int_clamped("AUTOBOT_WAKE_WORD_MAX_TEXT_CHARS", 10000, 1000, 100_000)


class WakeWordCheckRequest(BaseModel):
    """Request to check text for wake word"""

    text: str = Field(..., max_length=MAX_CHECK_TEXT_CHARS, description="Text to check for wake word")
    confidence: float = Field(default=1.0, ge=0.0, le=1.0, description="Recognition confidence")


class WakeWordCheckResponse(BaseModel):
    """Response for wake word check: whether the text matched, and the confidence only (#16247 ruling).

    A signed-in person also gets ``enabled``, ``addressed``, ``command`` and ``first_sentence`` (#20976); an anonymous
    caller does not.
    """

    detected: bool
    confidence: float = 0.0
    #: The wake word is switched on for the installation.
    enabled: Optional[bool] = None
    #: A sentence of the text begins with a wake word. Only then is the person speaking to AutoBot.
    addressed: Optional[bool] = None
    #: What follows that wake word; '' when it was said alone. Absent when nobody was addressed.
    command: Optional[str] = None
    #: That wake word stood in the first sentence of the text. Absent when nobody was addressed.
    first_sentence: Optional[bool] = None
