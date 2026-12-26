# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``chat_optimized`` keys its response cache on the temperature inference uses, not a fixed 0.7 (#23502)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from llm_shared.models import LLMResponse
from testkit.real_llm_service import load_real_llm_service

pytestmark = pytest.mark.asyncio

mod = load_real_llm_service()  # conftest stubs services.llm_service; this needs the real one
LLMService = mod.LLMService


@pytest.fixture
def service(monkeypatch):
    monkeypatch.setattr(mod, "build_optimized_system_prompt", AsyncMock(return_value="sys"))
    monkeypatch.setattr(mod, "vllm_default_model", lambda: "m")
    monkeypatch.setattr(mod, "chat_budget_refusal", AsyncMock(return_value=None))
    svc = LLMService(registry=MagicMock())
    svc._response_cache = MagicMock()
    svc._track_usage = AsyncMock()
    svc._calculate_cache_hit_rate = MagicMock()
    answers = iter(["cold answer", "other answer"])

    async def chat_completion(request):
        return LLMResponse(content=next(answers), model="m", provider="vllm", tokens_used=1)

    provider = MagicMock(
        chat_completion=AsyncMock(side_effect=chat_completion), answers_with=lambda _request: ("m", "")
    )
    svc._registry = MagicMock(get_provider_by_name=lambda _name: provider)
    return svc


async def _ask(svc, **llm_params):
    return await svc.chat_optimized("agent", "hello", "s1", **{"temperature": 0.0, **llm_params})


@pytest.mark.parametrize(
    "first,second",
    [
        ({"temperature": 0.1}, {"temperature": 0.2}),
        ({"max_tokens": 64}, {"max_tokens": 1024}),
        ({"structured_output": False}, {"structured_output": True}),
    ],
    ids=["temperature", "max_tokens", "structured_output"],
)
async def test_requests_differing_only_in_one_keyed_field_do_not_share_a_cached_response(service, first, second):
    keys = []
    store: dict = {}

    def generate(**kw):
        key = repr(sorted(kw.items(), key=lambda item: item[0]))  # conftest stubs the real keyer: same inputs, same key
        keys.append(key)
        return key

    service._response_cache.generate_cache_key = generate
    service._response_cache.get = AsyncMock(side_effect=lambda key: store.get(key))
    service._response_cache.set = AsyncMock(side_effect=lambda key, value: store.__setitem__(key, value))

    one = await _ask(service, **first)
    two = await _ask(service, **second)

    assert keys[0] != keys[1]
    assert (one.content, two.content) == ("cold answer", "other answer")
