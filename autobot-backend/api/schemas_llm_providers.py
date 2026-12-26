# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Response models of the provider switching routes (``api/llm_providers.py``)."""

from __future__ import annotations

from typing import Any, Dict, List

from pydantic import BaseModel, Field


class LLMProviderSwitchData(BaseModel):
    """Response data for POST and DELETE /llm/switch."""

    success: bool = True
    provider: str = ""
    model: str = ""


class LLMProviderListData(BaseModel):
    """Response data for GET /llm/providers."""

    active_provider: str = ""
    switched: bool = False
    switch_error: str = ""
    providers: List[Dict[str, Any]] = Field(default_factory=list)


class LLMProviderTestData(BaseModel):
    """Response data for POST /llm/providers/{provider_name}/test."""

    provider: str = ""
    available: bool = False
    error: str | None = None
