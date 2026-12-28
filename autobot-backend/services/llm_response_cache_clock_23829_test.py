# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A request whose system prompt holds the time to the second is not cached on either path (#23829).

The prompt comes from the real ``get_optimized_prompt``, so a changed dynamic template that the rule no longer
recognises fails here.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from llm_shared.models import LLMRequest, LLMResponse
from testkit.real_llm_service import load_real_llm_service

mod = load_real_llm_service()


def _real_prompt() -> str:
    from prompt_manager import get_optimized_prompt

    return get_optimized_prompt(base_prompt_key="chat.system_prompt", session_id="s1")


def _service(monkeypatch, system_prompt: str):
    monkeypatch.setattr(mod, "build_optimized_system_prompt", AsyncMock(return_value=system_prompt))
    monkeypatch.setattr(mod, "vllm_default_model", lambda: "m")
    monkeypatch.setattr(mod, "chat_budget_refusal", AsyncMock(return_value=None))
    reply = LLMResponse(content="answer", model="m", provider="vllm", tokens_used=1)
    provider = MagicMock(
        provider_name="vllm",
        chat_completion=AsyncMock(return_value=reply),
        answers_with=lambda _request: ("m", ""),
    )
    svc = mod.LLMService(
        registry=MagicMock(
            get_provider_for_request=AsyncMock(return_value=provider),
            get_provider_by_name=lambda _name: provider,
        )
    )
    svc._response_cache = MagicMock(get=AsyncMock(return_value=None), set=AsyncMock())
    svc._track_usage = AsyncMock()
    return svc


async def _via_chat(svc, system_prompt):
    messages = [{"role": "system", "content": system_prompt}, {"role": "user", "content": "hi"}]
    await svc.chat(messages, temperature=0.0)


async def _via_chat_optimized(svc, _system_prompt):
    await svc.chat_optimized("agent", "hi", "s1", temperature=0.0)


_PATHS = pytest.mark.parametrize("ask", [_via_chat, _via_chat_optimized], ids=["chat", "chat_optimized"])


@pytest.mark.asyncio
@_PATHS
async def test_the_real_dynamic_prompt_is_neither_read_nor_stored(monkeypatch, ask):
    prompt = _real_prompt()
    svc = _service(monkeypatch, prompt)

    await ask(svc, prompt)

    svc._response_cache.get.assert_not_awaited()
    svc._response_cache.set.assert_not_awaited()


@pytest.mark.asyncio
@_PATHS
async def test_a_prompt_without_the_clock_is_still_cached(monkeypatch, ask):
    prompt = "Session ID: s1\nDate: 2026-01-01\nStandup time: 09:30"
    svc = _service(monkeypatch, prompt)

    await ask(svc, prompt)

    svc._response_cache.get.assert_awaited_once()
    svc._response_cache.set.assert_awaited_once()


def test_a_clock_in_a_user_message_does_not_stop_caching():
    messages = [{"role": "user", "content": "Time: 12:00:00"}]

    assert mod.LLMService._is_cacheable(MagicMock(_response_cache=object()), LLMRequest(messages=messages), 0.0, True)
