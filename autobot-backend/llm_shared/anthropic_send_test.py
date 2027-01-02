# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The Claude adapter's sender answers from the provider or raises (#24527)."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from llm_shared.anthropic_send import SPEND_SITE, send_to_anthropic
from llm_shared.models import LLMResponse
from llm_shared.providers.anthropic import ADAPTER_SUBMITTED, _apply_adapter_pre_send
from utils.degradation_cache import NoSenderError, SendFailedError


@pytest.fixture(autouse=True)
def switch():
    """The provider switch, which allows Anthropic unless a test says otherwise."""
    with patch("llm_shared.anthropic_send.switch_allows", new=AsyncMock(return_value=True)) as allows:
        yield allows


def _registry(provider):
    registry = MagicMock()
    registry.get_provider = AsyncMock(return_value=provider)
    return patch("llm_shared.anthropic_send.get_provider_registry", return_value=registry)


def _provider(**response):
    provider = MagicMock()
    provider.chat_completion = AsyncMock(return_value=LLMResponse(**response))
    return provider


@pytest.mark.asyncio
async def test_the_providers_answer_is_returned_and_the_adapter_hook_is_skipped():
    provider = _provider(content="real answer")
    with _registry(provider):
        assert await send_to_anthropic("hello") == "real answer"

    request = provider.chat_completion.call_args.args[0]
    assert request.messages == [{"role": "user", "content": "hello"}]
    assert request.metadata[ADAPTER_SUBMITTED] is True
    adapter = MagicMock(is_initialized=True, optimize_request=AsyncMock())
    with patch("llm_shared.providers.anthropic._get_adapter_sync", return_value=adapter):
        await _apply_adapter_pre_send(request, "general")
    adapter.optimize_request.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_provider_error_raises():
    with _registry(_provider(content="", error="boom")), pytest.raises(SendFailedError):
        await send_to_anthropic("hello")


@pytest.mark.asyncio
async def test_no_provider_raises():
    with _registry(None), pytest.raises(NoSenderError):
        await send_to_anthropic("hello")


@pytest.mark.asyncio
async def test_the_call_reports_its_spend_once():
    provider = _provider(content="real answer", usage={"prompt_tokens": 3, "completion_tokens": 2})
    with _registry(provider), patch("llm_shared.anthropic_send.report_spend", new=AsyncMock()) as report:
        await send_to_anthropic("hello")

    request = provider.chat_completion.call_args.args[0]
    report.assert_awaited_once_with(provider.chat_completion.return_value, site=SPEND_SITE, metadata=request.metadata)


@pytest.mark.asyncio
async def test_a_switch_away_from_anthropic_sends_nothing(switch):
    switch.return_value = False
    provider = _provider(content="real answer")

    with _registry(provider), pytest.raises(NoSenderError, match="switched away from Anthropic"):
        await send_to_anthropic("hello")

    switch.assert_awaited_once_with("anthropic")
    provider.chat_completion.assert_not_awaited()
