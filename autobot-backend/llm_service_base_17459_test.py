# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The model service needs llm:call of a package and then runs as the base (#17459)."""

from services.llm_service import LLMService


def test_the_model_calls_are_base_services() -> None:
    for name in ("chat", "stream", "chat_optimized"):
        assert hasattr(getattr(LLMService, name), "__wrapped__"), name
