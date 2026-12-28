# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a caller gets when the external-API switch refuses the provider it would have used (#23874)."""

from __future__ import annotations

import socket
from typing import AsyncIterator, List

import pytest
from fastapi import HTTPException

import api.chat_compare as compare_mod
import llm_shared
from api.openai_compat import _select_provider_or_503
from autobot_shared.llm_provider_order import ORDER_ENV_VAR
from services.llm_fallback_chain import resolve_attempt_provider

from .base_provider import BaseProvider
from .model_fallback_coordinator import ModelFallbackCoordinator
from .models import LLMRequest, LLMResponse
from .provider_registry import ProviderRegistry
from .run_credentials import RunCredentialContext, set_run_credentials

_SWITCH = "AUTOBOT_DISABLE_EXTERNAL_APIS"


class _Operators(BaseProvider):
    """A provider the operator registered; counts what reaches it."""

    def __init__(self, name: str, up: bool = True) -> None:
        super().__init__(settings={})
        self.provider_name = name
        self.up = up
        self.calls = 0

    async def _chat_completion_impl(self, request: LLMRequest) -> LLMResponse:
        self.calls += 1
        return LLMResponse(content="from the operator", model="m", provider=self.provider_name)

    async def stream_completion(self, request: LLMRequest) -> AsyncIterator[str]:
        self.calls += 1
        yield "from the operator"

    async def is_available(self) -> bool:
        return self.up

    async def list_models(self) -> List[str]:
        return []


def _request() -> LLMRequest:
    return LLMRequest(messages=[{"role": "user", "content": "hi"}], model_name="m")


def _registry(*providers: BaseProvider) -> ProviderRegistry:
    registry = ProviderRegistry()
    for provider in providers:
        registry.register(provider)
    registry.set_fallback_chain([provider.provider_name for provider in providers])
    return registry


@pytest.fixture(autouse=True)
def switch_on(monkeypatch):
    monkeypatch.setenv(_SWITCH, "true")
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_k: [(socket.AF_INET, 0, 0, "", ("93.184.216.34", 0))])


@pytest.mark.asyncio
async def test_a_run_whose_own_provider_is_refused_never_moves_to_the_operators():
    operators = [_Operators("openai"), _Operators("ollama")]
    registry = _registry(*operators)
    own = {"api_key": "run-key", "base_url": "http://caller.example.test"}  # pragma: allowlist secret

    set_run_credentials(RunCredentialContext(provider_credentials={"openai": own}))
    try:
        provider, failure = await resolve_attempt_provider(registry, "openai", None)
        response = await provider.chat_completion(_request())
    finally:
        set_run_credentials(None)

    assert failure is None
    assert provider not in operators
    assert provider.settings["api_key"] == "run-key"  # pragma: allowlist secret
    assert _SWITCH in (response.error or "")
    assert [operator.calls for operator in operators] == [0, 0]


@pytest.mark.asyncio
async def test_a_permitted_local_provider_is_used_instead_of_a_refused_one():
    cloud, local = _Operators("openai"), _Operators("ollama")

    provider, failure = await resolve_attempt_provider(_registry(cloud, local), None, None)

    assert (provider, failure) == (local, None)


@pytest.mark.asyncio
async def test_with_no_permitted_provider_left_every_caller_is_told_it_is_the_switch(monkeypatch):
    registry = _registry(_Operators("openai"), _Operators("ollama", up=False))
    monkeypatch.setattr(llm_shared, "get_provider_registry", lambda: registry)

    provider, chat = await resolve_attempt_provider(registry, None, None)
    dispatched = (await ModelFallbackCoordinator._dispatch(_request(), registry)).error
    _, compared = await compare_mod._resolve_provider("openai/m", _request())
    with pytest.raises(HTTPException) as compat:
        await _select_provider_or_503(registry, _request())

    assert provider is None
    for told in (chat, dispatched, compared, compat.value.detail):
        assert _SWITCH in told
        assert "openai" in told
    assert "ollama" not in chat  # it is down, not refused


@pytest.mark.asyncio
@pytest.mark.parametrize("chain,blamed", [(["ollama"], False), (["ollama", "openai"], True)])
async def test_the_switch_is_blamed_only_for_a_provider_the_request_could_have_used(monkeypatch, chain, blamed):
    """OpenAI is registered in both cases; the configured order leaves it out of the first."""
    monkeypatch.setenv(ORDER_ENV_VAR, ",".join(chain))
    registry = _registry(_Operators("ollama", up=False), _Operators("openai"))
    registry.set_fallback_chain(chain)
    monkeypatch.setattr(llm_shared, "get_provider_registry", lambda: registry)

    _, chat = await resolve_attempt_provider(registry, None, None)
    dispatched = (await ModelFallbackCoordinator._dispatch(_request(), registry)).error
    _, compared = await compare_mod._resolve_provider("ollama/m", _request())
    with pytest.raises(HTTPException) as compat:
        await _select_provider_or_503(registry, _request())

    assert [_SWITCH in (told or "") for told in (chat, dispatched, compared, compat.value.detail)] == [blamed] * 4


@pytest.mark.asyncio
async def test_the_switch_is_not_blamed_for_a_provider_that_is_only_down():
    assert await resolve_attempt_provider(_registry(_Operators("ollama", up=False)), None, None) == (None, None)
