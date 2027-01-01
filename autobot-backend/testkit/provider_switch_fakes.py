# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Fake Redis, providers and registry for the provider switch tests (#23730)."""

from types import SimpleNamespace

from llm_shared.fallback_chain import FallbackChain, FallbackChainManager
from llm_shared.models import LLMResponse
from services.llm_provider_switch import SharedSwitchStore


def redis(data: dict, *, down: bool = False) -> SimpleNamespace:
    async def get(key):
        if down:
            raise ConnectionError("redis down")
        return data.get(key)

    async def put(key, value):
        data[key] = value

    async def delete(key):
        data.pop(key, None)

    return SimpleNamespace(get=get, set=put, delete=delete)


def store(client) -> SharedSwitchStore:
    async def factory():
        return client

    return SharedSwitchStore(client_factory=factory)


def _provider(name: str, calls: list, error: str | None, default_model: str) -> SimpleNamespace:
    async def chat_completion(request):
        calls.append((name, request.model_name))
        return LLMResponse(content="" if error else name, model=request.model_name or "", provider=name, error=error)

    async def stream_completion(request):
        calls.append((name, request.model_name))
        yield name

    return SimpleNamespace(
        provider_name=name,
        chat_completion=chat_completion,
        stream_completion=stream_completion,
        _default_model_name=lambda: default_model,
        answers_with=lambda request: (request.model_name or default_model, f"endpoint-of-{name}"),
    )


def registry(*, down=(), errors=None, default_models=None) -> SimpleNamespace:
    """``alpha`` is the default; like the real registry, a named provider that is down falls through to it."""
    calls: list = []
    providers = {
        n: _provider(n, calls, (errors or {}).get(n), (default_models or {}).get(n, ""))
        for n in ("alpha", "beta", "gamma", "ollama")
    }
    pins: dict = {}

    async def get_provider_for_request(provider_name=None, conversation_id=None, **_kwargs):
        for name in (provider_name, pins.get(conversation_id), "alpha", "gamma"):
            if name and name not in down:
                return providers[name]
        return None

    async def health_check_all():
        return {n: n not in down for n in providers}

    return SimpleNamespace(
        calls=calls,
        pins=pins,
        get_provider_for_request=get_provider_for_request,
        health_check_all=health_check_all,
        list_providers=lambda: [{"name": n} for n in providers],
        get_conversation_provider_name=pins.get,
        set_conversation_provider=pins.__setitem__,
        clear_conversation_provider=lambda conversation_id: pins.pop(conversation_id, None),
        get_provider_by_name=providers.get,
    )


def empty_cache() -> SimpleNamespace:
    """A response cache that can be awaited, finds nothing and keeps nothing."""

    async def get(_key):
        return None

    async def put(_key, _value):
        return None

    return SimpleNamespace(generate_cache_key=lambda **_parts: "key", get=get, set=put)


def llm_service(module, providers, **options):
    """The real ``LLMService`` of *module* over the fake *providers*.

    They say what answers them, so a low-temperature call asks the response cache; the conftest's stub of that
    cache cannot be awaited.
    """
    service = module.LLMService(registry=providers, **options)
    service._response_cache = empty_cache()
    return service


def chains(*entries: FallbackChain) -> FallbackChainManager:
    manager = FallbackChainManager.__new__(FallbackChainManager)
    manager._chains = {}
    for chain in entries:
        manager.register_chain(chain)
    return manager
