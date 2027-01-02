# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The quality figures on the knowledge stats response (#22027)."""

from __future__ import annotations

from pydantic import BaseModel


class KnowledgeQualityFigures(BaseModel):
    """``quality_status`` is ``ok`` or ``unavailable``; no number is given for what could not be read."""

    quality_status: str = "unavailable"
    #: 0 to 100; ``None`` when there is nothing to score or it could not be read.
    quality_score: float | None = None
    warnings_count: int | None = None
    #: Administrators only.
    quarantined_count: int | None = None
