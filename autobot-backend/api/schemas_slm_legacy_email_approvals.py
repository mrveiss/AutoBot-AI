# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Schemas for the SLM legacy-email approval read route (#18395)."""

from __future__ import annotations

from pydantic import BaseModel


class LegacyEmailApproval(BaseModel):
    """What the SLM needs to verify a rewrite request, and nothing more."""

    status: str
    action: str | None = None
    slm_ids: list[str] = []
