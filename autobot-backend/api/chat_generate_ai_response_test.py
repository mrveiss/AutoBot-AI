# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Contract tests for ``api.chat._generate_ai_response`` (#7047).

Two regressions shipped silently in the same helper after the #3185
LLMInterface retirement:

  1. ``api/chat.py:106`` imported from a non-existent ``llm_service`` module
     (canonical path is ``services.llm_service``); function-scoped, so it
     fired only on first call.

  2. ``api/chat.py:543`` had ``hasattr(llm_service, "generate_response")``
     guarding a method that LLMService never exposed. The else-branch ran
     for every chat request — users got a canned "I'm currently unable
     to generate a response" string instead of the model's reply.

These tests pin the migrated shape so the same class of drift can't
recur silently.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from llm_shared.types import LLMType
from tests.fixtures import make_llm_response as _make_llm_response_factory


@pytest.fixture
def make_llm_response():
    """Canonical LLMResponse factory (#7134) — wraps the shared
    ``tests.fixtures.make_llm_response`` so each test reads the same shape.
    """
    return _make_llm_response_factory


@pytest.mark.asyncio
async def test_generate_ai_response_returns_model_content_on_success(make_llm_response: Any) -> None:
    """Happy path: LLMResponse.content surfaces in the result dict."""
    from api.chat import _generate_ai_response

    llm_service = AsyncMock()
    llm_service.chat = AsyncMock(return_value=make_llm_response(content="Hello, world!", error=None))

    ai_response, llm_response = await _generate_ai_response(
        llm_service=llm_service,
        llm_context=[{"role": "user", "content": "hi"}],
        session_id="s-123",
        request_id="r-abc",
    )

    # #9043: helper returns (dict, LLMResponse) for token tracking.
    # #22123: the stored reply carries its message type and model; no usage key when the provider reported none.
    assert ai_response == {
        "content": "Hello, world!",
        "role": "assistant",
        "metadata": {"message_type": "llm_response", "model": "mock"},
    }
    assert llm_response is not None
    # Pin the call shape — confirms migrated args reach LLMService.chat correctly.
    # #11585: model_name/provider_name default to None (no per-request override).
    llm_service.chat.assert_awaited_once_with(
        messages=[{"role": "user", "content": "hi"}],
        conversation_id="s-123",
        provider_name=None,
        model_name=None,
        request_id="r-abc",
        llm_type=LLMType.CHAT,  # #23428: the CHAT tier, as the GUI workflow path asks
    )


@pytest.mark.asyncio
async def test_generate_ai_response_falls_back_when_llm_returns_error(make_llm_response: Any) -> None:
    """LLMResponse.error truthy → user-friendly fallback message."""
    from api.chat import _generate_ai_response

    llm_service = AsyncMock()
    llm_service.chat = AsyncMock(return_value=make_llm_response(content="", error="rate limit exceeded"))

    ai_response, llm_response = await _generate_ai_response(
        llm_service=llm_service,
        llm_context=[{"role": "user", "content": "hi"}],
        session_id="s-1",
        request_id="r-1",
    )

    assert ai_response["role"] == "assistant"
    assert llm_response is None
    # Must NOT leak the underlying error message to the user — fallback string only.
    assert "I encountered an error" in ai_response["content"]
    assert "rate limit" not in ai_response["content"]


@pytest.mark.asyncio
async def test_generate_ai_response_falls_back_when_chat_raises(make_llm_response: Any) -> None:
    """Network/runtime exception in chat() → user-friendly fallback."""
    from api.chat import _generate_ai_response

    llm_service = AsyncMock()
    llm_service.chat = AsyncMock(side_effect=RuntimeError("boom"))

    ai_response, llm_response = await _generate_ai_response(
        llm_service=llm_service,
        llm_context=[{"role": "user", "content": "hi"}],
        session_id="s-1",
        request_id="r-1",
    )

    assert ai_response["role"] == "assistant"
    assert llm_response is None
    assert "I encountered an error" in ai_response["content"]
    # Underlying exception detail must not surface in user-facing string.
    assert "boom" not in ai_response["content"]


@pytest.mark.asyncio
async def test_generate_ai_response_does_not_call_legacy_generate_response(make_llm_response: Any) -> None:
    """Regression pin: post-#3185 the helper must call .chat(), never
    .generate_response() (which was the deleted LLMInterface method).
    Catches the original #7047 silent-fallback bug if reintroduced.
    """
    from api.chat import _generate_ai_response

    llm_service = AsyncMock()
    llm_service.chat = AsyncMock(return_value=make_llm_response(content="ok", error=None))
    # If a future caller hits this attribute, the test fails — locks the migration.
    llm_service.generate_response = AsyncMock(side_effect=AssertionError("legacy method"))

    ai_response, _llm_response = await _generate_ai_response(
        llm_service=llm_service,
        llm_context=[{"role": "user", "content": "hi"}],
        session_id="s-1",
        request_id="r-1",
    )

    assert ai_response["content"] == "ok"
    llm_service.generate_response.assert_not_awaited()
    llm_service.chat.assert_awaited_once()


@pytest.mark.asyncio
async def test_thinking_on_reaches_the_final_anthropic_sdk_kwargs(make_llm_response: Any) -> None:
    """#20922: the thinking toggle and budget of a chat reach the SDK request, shaped for the model."""
    from api.chat import _generate_ai_response
    from llm_shared.models import LLMRequest
    from llm_shared.providers.anthropic import AnthropicProvider

    llm_service = AsyncMock()
    llm_service.chat = AsyncMock(return_value=make_llm_response(content="ok", error=None))

    await _generate_ai_response(
        llm_service=llm_service,
        llm_context=[{"role": "user", "content": "hi"}],
        session_id="s-1",
        request_id="r-1",
        reasoning_effort="auto",
        thinking=(True, 6000),
    )

    metadata = llm_service.chat.await_args.kwargs["metadata"]
    request = LLMRequest(messages=[{"role": "user", "content": "hi"}], metadata=metadata)
    provider = AnthropicProvider(settings={"api_key": "k"})
    legacy, _headers, _preserve = provider._build_request_kwargs("claude-sonnet-4-5", request)
    assert legacy["thinking"] == {"type": "enabled", "budget_tokens": 6000}
    adaptive, _headers, _preserve = provider._build_request_kwargs("claude-opus-4-7", request)
    assert adaptive["thinking"] == {"type": "adaptive"}


@pytest.mark.asyncio
async def test_thinking_off_sends_no_thinking_and_keeps_the_effort(make_llm_response: Any) -> None:
    from api.chat import _generate_ai_response

    llm_service = AsyncMock()
    llm_service.chat = AsyncMock(return_value=make_llm_response(content="ok", error=None))

    await _generate_ai_response(
        llm_service=llm_service,
        llm_context=[{"role": "user", "content": "hi"}],
        session_id="s-1",
        request_id="r-1",
        reasoning_effort="high",
    )

    assert llm_service.chat.await_args.kwargs["metadata"] == {"api_kwargs": {"reasoning_effort": "high"}}


@pytest.mark.asyncio
async def test_generate_ai_response_keeps_the_text_of_an_answer_that_stopped_early(make_llm_response: Any) -> None:
    """#24603: /chat answers with the text received and the incomplete mark, not with the error alone."""
    from api.chat import _generate_ai_response

    response = make_llm_response(content="Hel", error="model runner stopped")
    response.finish_reason = "incomplete"
    service = MagicMock(chat=AsyncMock(return_value=response))

    ai_response, llm_response = await _generate_ai_response(service, [], "s1", "r1")

    assert (ai_response["content"], ai_response["metadata"]["finish_reason"]) == ("Hel", "incomplete")
    assert llm_response is response
