# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The response-cache key knows which endpoint and model stand behind a provider's name (#23834).

The providers are real; only ``chat_completion`` is replaced, so what each one says answers a request is its own.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

import llm_shared.base_provider as base_mod
import services.llm_response_cache_mixin as mixin_mod
from autobot_shared.content_digest import content_digest
from autobot_shared.endpoint_identity import endpoint_without_credentials
from llm_shared.models import LLMRequest, LLMResponse
from llm_shared.providers.custom_openai import CustomOpenAIProvider
from llm_shared.providers.ollama_provider import OllamaProvider
from llm_shared.providers.vllm_base import VLLMBaseProvider
from testkit.real_llm_cache import load_real_llm_cache
from testkit.real_llm_service import load_real_llm_service

mod = load_real_llm_service()
cache_mod = load_real_llm_cache()

_MESSAGES = [{"role": "user", "content": "hi"}]
_SECRETS = ("alice-token", "s3cret-pass", "qwerty-key-123")  # pragma: allowlist secret
_SECRET_URL = "https://alice-token:s3cret-pass@llm.internal/v1?api_key=qwerty-key-123"  # pragma: allowlist secret


def _provider(base_url: str, reply: str = "answer", default_model: str = "model-a") -> CustomOpenAIProvider:
    provider = CustomOpenAIProvider(settings={"base_url": base_url, "default_model": default_model, "api_key": "k"})
    response = LLMResponse(content=reply, model=default_model, provider=provider.provider_name)
    provider.chat_completion = AsyncMock(return_value=response)
    return provider


@pytest.fixture
def service(monkeypatch):
    monkeypatch.setattr(cache_mod, "get_async_redis_client", AsyncMock(return_value=None))
    monkeypatch.setattr(mixin_mod, "CachedResponse", cache_mod.CachedResponse)
    monkeypatch.setattr(mod, "chat_budget_refusal", AsyncMock(return_value=None))
    registry = MagicMock()
    registry.get_provider_for_request = AsyncMock(side_effect=lambda **_kw: registry.current)
    svc = mod.LLMService(registry=registry)
    svc._response_cache = cache_mod.LLMResponseCache(memory_cache_max_size=20, redis_ttl=60)
    svc._track_usage = AsyncMock()
    return svc


async def _ask(svc, provider) -> str:
    svc._registry.current = provider
    return (await svc.chat(_MESSAGES, temperature=0.0)).content


@pytest.mark.asyncio
async def test_providers_of_one_name_on_different_endpoints_do_not_share_a_reply(service):
    one = _provider("http://one.internal/v1", "from one")
    two = _provider("http://two.internal/v1", "from two")

    assert one.provider_name == two.provider_name
    assert [await _ask(service, one), await _ask(service, two)] == ["from one", "from two"]
    assert await _ask(service, _provider("http://one.internal/v1", "unused")) == "from one"


@pytest.mark.asyncio
async def test_a_new_default_model_is_a_new_key_for_a_request_that_names_no_model(service):
    provider = _provider("http://one.internal/v1", "from model a")
    first = await _ask(service, provider)

    provider.settings["default_model"] = "model-b"
    provider.chat_completion.return_value = LLMResponse(content="from model b", provider=provider.provider_name)

    assert [first, await _ask(service, provider)] == ["from model a", "from model b"]


def test_no_credential_is_part_of_the_key_material(service):
    provider = _provider(_SECRET_URL)
    service._response_cache.generate_cache_key = MagicMock(return_value="k")

    service._response_key(LLMRequest(messages=_MESSAGES), provider)

    keyed = service._response_cache.generate_cache_key.call_args.kwargs
    identity = provider.endpoint_identity()
    assert keyed["options"]["endpoint"] == content_digest(identity)
    assert "llm.internal/v1" in identity
    assert not any(secret in identity or secret in repr(keyed) for secret in _SECRETS)


@pytest.mark.asyncio
async def test_an_endpoint_that_cannot_be_resolved_is_not_shared_and_never_logged(service, monkeypatch):
    log = MagicMock()
    monkeypatch.setattr(base_mod, "logger", log)
    provider = _provider("http://one.internal/v1")
    monkeypatch.setattr(provider, "_resolve_base_url", MagicMock(side_effect=RuntimeError(_SECRET_URL)))

    await _ask(service, provider)
    await _ask(service, provider)

    assert provider.chat_completion.await_count == 2
    assert service._response_cache.size == 0
    assert log.debug.called
    assert not any(secret in repr(log.mock_calls) for secret in _SECRETS)


def test_accounts_on_one_endpoint_share_an_identity_and_an_unparseable_url_has_none():
    assert endpoint_without_credentials(_SECRET_URL) == endpoint_without_credentials(
        "https://bob:other@llm.internal/v1?api_key=different-456"  # pragma: allowlist secret
    )
    assert endpoint_without_credentials("http://[broken") is None


@pytest.mark.parametrize(
    "provider,request_model,sent",
    [
        (OllamaProvider(settings={"default_model": "local-a"}), None, "local-a"),
        (OllamaProvider(settings={"default_model": "local-a"}), "asked", "asked"),
        (VLLMBaseProvider(settings={"model": "loaded"}), "asked", "loaded"),
    ],
    ids=["ollama_default", "ollama_named", "vllm_ignores_the_name"],
)
def test_a_provider_states_the_model_it_really_sends(provider, request_model, sent):
    assert provider.model_sent_for(LLMRequest(messages=_MESSAGES, model_name=request_model)) == sent
