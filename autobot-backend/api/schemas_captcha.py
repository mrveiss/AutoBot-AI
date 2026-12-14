# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Response schemas for GET /captcha/pending (#22232)."""

from typing import Dict, Optional

from pydantic import BaseModel, Field


class CaptchaPendingEntry(BaseModel):
    """One CAPTCHA awaiting human resolution."""

    status: str
    url: str = ""
    captcha_type: str = "unknown"
    timeout_seconds: float = 0.0
    expires_at: Optional[str] = None


class CaptchaPendingData(BaseModel):
    """Response data for GET /captcha/pending: entries keyed by CAPTCHA id."""

    success: bool = True
    pending_captchas: Dict[str, CaptchaPendingEntry] = Field(default_factory=dict)
    count: int = 0
    timestamp: str = ""
