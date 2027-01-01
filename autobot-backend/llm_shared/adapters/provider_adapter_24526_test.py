# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The three provider adapters diagnose through one method and keep their vendor's differences (#24526)."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from llm_shared.adapters.anthropic_adapter import AnthropicAdapter
from llm_shared.adapters.groq_adapter import GroqAdapter
from llm_shared.adapters.openai_adapter import OpenAIAdapter

_ADAPTERS = [AnthropicAdapter, GroqAdapter, OpenAIAdapter]


def _adapter(cls, *, key="k", models=(), raising=False):
    adapter = cls()
    adapter._resolved_api_key = lambda: key
    failure = OSError("https://user:secret@host") if raising else None
    adapter._provider = MagicMock(
        list_models=AsyncMock(return_value=list(models), side_effect=failure),
        is_available=AsyncMock(return_value=True, side_effect=failure),
    )
    return adapter


@pytest.mark.parametrize("cls", _ADAPTERS)
async def test_a_missing_key_is_the_only_finding(cls):
    result = await _adapter(cls, key=None).test_environment()

    assert (result.healthy, result.adapter_type) == (False, cls().adapter_type)
    assert [d.message for d in result.diagnostics] == [f"{cls.vendor} API key not configured"]


@pytest.mark.parametrize(("cls", "healthy"), [(AnthropicAdapter, True), (GroqAdapter, True), (OpenAIAdapter, False)])
async def test_each_vendor_keeps_its_verdict_when_no_model_is_named(cls, healthy):
    result = await _adapter(cls).test_environment()

    assert result.healthy is healthy


@pytest.mark.parametrize("cls", [AnthropicAdapter, GroqAdapter])
async def test_a_failed_discovery_answers_with_the_static_list(cls):
    adapter = _adapter(cls, raising=True)

    result = await adapter.test_environment()

    assert result.healthy is False
    assert result.models_available == adapter._static_models()


async def test_a_failure_is_reported_and_logged_without_its_text():
    with patch("llm_shared.adapters.base.logger") as log:
        result = await _adapter(OpenAIAdapter, raising=True).test_environment()

    assert [d.message for d in result.diagnostics] == ["API key configured", "API call failed"]
    assert "secret" not in str(log.warning.call_args)
