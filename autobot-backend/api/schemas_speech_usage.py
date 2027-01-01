# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Response models of ``api/analytics_speech_usage.py`` (#24516)."""

from typing import List, Literal

from pydantic import BaseModel

from api.schemas_analytics import UsageSummaryResponse


class SpeechUsageRow(BaseModel):
    direction: Literal["recognition", "output"]
    provider: str
    #: "" where the provider is asked for no model.
    model: str
    unit: Literal["seconds", "characters"]
    amount: float
    #: Requests whose length is not known; they are not in ``amount``.
    amount_unknown_requests: int
    requests: int
    failed: int
    #: The priced requests only; ``unknown_cost_requests`` stands beside it.
    known_cost_usd: float
    unknown_cost_requests: int


class SpeechUsageResponse(BaseModel):
    """Response for GET /analytics/cost/speech."""

    rows: List[SpeechUsageRow]
    requests: int
    failed: int
    known_cost_usd: float
    unknown_cost_requests: int


class UsageSummaryWithSpeech(UsageSummaryResponse):
    """GET /usage/summary: the language-model figures, and external speech beside them; None when unreadable."""

    speech: SpeechUsageResponse | None = None
