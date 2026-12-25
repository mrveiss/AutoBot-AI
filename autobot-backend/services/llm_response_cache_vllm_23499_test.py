# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""On vLLM the response-cache key holds the sampling values the engine is sent, not the caller's (#23499)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from llm_shared.models import VLLM_UNSET_TOP_P, LLMRequest, LLMResponse
from llm_shared.providers.vllm_base import VLLMBaseProvider
from testkit.real_llm_service import load_real_llm_service

mod = load_real_llm_service()


@pytest.fixture
def service(monkeypatch):
    monkeypatch.setattr(mod, "build_optimized_system_prompt", AsyncMock(return_value="sys"))
    monkeypatch.setattr(mod, "vllm_default_model", lambda: "m")
    monkeypatch.setattr(mod, "chat_budget_refusal", AsyncMock(return_value=None))
    provider = VLLMBaseProvider(settings={"model": "m"})
    provider.chat_completion = AsyncMock(return_value=LLMResponse(content="answer", model="m", provider="vllm"))
    svc = mod.LLMService(registry=MagicMock(get_provider_by_name=lambda _name: provider))
    svc.keyed = []
    svc._response_cache = MagicMock(
        generate_cache_key=lambda **fields: svc.keyed.append(fields) or repr(fields),
        get=AsyncMock(return_value=None),
        set=AsyncMock(),
    )
    svc._track_usage = AsyncMock()
    return svc


async def _keyed(svc, **fields) -> dict:
    """The fields of the first key ``chat_optimized`` builds for one call."""
    svc.keyed.clear()
    await svc.chat_optimized("agent", "hi", "s1", **{"temperature": 0.0, **fields})
    return svc.keyed[0]


@pytest.mark.asyncio
async def test_an_unset_top_p_is_keyed_as_the_default_that_is_sent(service):
    keyed = await _keyed(service)
    sent = VLLMBaseProvider._inference_kwargs(LLMRequest(messages=[], temperature=0.0))

    assert keyed["top_p"] == sent["top_p"] == VLLM_UNSET_TOP_P
    assert keyed["temperature"] == sent["temperature"]
    assert keyed["max_tokens"] == sent["max_tokens"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "first,second",
    [
        ({"top_p": 0.5}, {"top_p": 0.6}),
        ({"temperature": 0.1}, {"temperature": 0.2}),
        ({"max_tokens": 64}, {"max_tokens": 1024}),  # the caller's own cap is sent (#23832)
        ({"stop": ["a"]}, {"stop": ["b"]}),
        ({"frequency_penalty": 0.1}, {"frequency_penalty": 0.2}),
        ({"presence_penalty": 0.1}, {"presence_penalty": 0.2}),
    ],
    ids=["top_p", "temperature", "max_tokens", "stop", "frequency_penalty", "presence_penalty"],
)
async def test_requests_differing_in_what_is_sent_get_different_keys(service, first, second):
    assert await _keyed(service, **first) != await _keyed(service, **second)
