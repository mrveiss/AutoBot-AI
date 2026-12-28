# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Structured requests that differ only in ``json_schema`` never share a cached reply (#23584).

Runs the real ``LLMResponseCache``: conftest stubs ``llm_shared.cache``, and a fake keyer would only prove that
the schema was handed over, not that it changes the key.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

import services.llm_response_cache_mixin as mixin_mod
from llm_shared.models import LLMResponse
from testkit.real_llm_cache import load_real_llm_cache
from testkit.real_llm_service import load_real_llm_service

mod = load_real_llm_service()

cache_mod = load_real_llm_cache()

_SCHEMA = {"type": "object", "properties": {"a": {"type": "string"}, "b": {"type": "integer"}}}
_REORDERED = {"properties": {"b": {"type": "integer"}, "a": {"type": "string"}}, "type": "object"}
_OTHER = {"type": "object", "properties": {"c": {"type": "boolean"}}}


def _key(**fields) -> str:
    messages = [{"role": "user", "content": "give json"}]
    return cache_mod.LLMResponseCache.generate_cache_key(None, messages, "m", 0.0, structured_output=True, **fields)


@pytest.fixture
def service(monkeypatch):
    monkeypatch.setattr(cache_mod, "get_async_redis_client", AsyncMock(return_value=None))
    monkeypatch.setattr(mixin_mod, "CachedResponse", cache_mod.CachedResponse)
    monkeypatch.setattr(mod, "build_optimized_system_prompt", AsyncMock(return_value="sys"))
    monkeypatch.setattr(mod, "vllm_default_model", lambda: "m")
    monkeypatch.setattr(mod, "chat_budget_refusal", AsyncMock(return_value=None))
    answers = iter(["first answer", "second answer"])

    async def chat_completion(request):
        return LLMResponse(content=next(answers), model="m", provider="vllm", tokens_used=1)

    provider = MagicMock(
        provider_name="vllm",
        chat_completion=AsyncMock(side_effect=chat_completion),
        answers_with=lambda _request: ("m", ""),
    )
    registry = MagicMock(
        get_provider_for_request=AsyncMock(return_value=provider),
        get_provider_by_name=lambda _name: provider,
    )
    svc = mod.LLMService(registry=registry)
    svc._response_cache = cache_mod.LLMResponseCache(memory_cache_max_size=10, redis_ttl=60)
    svc._track_usage = AsyncMock()
    return svc


async def _via_chat(svc, schema):
    messages = [{"role": "user", "content": "give json"}]
    return await svc.chat(messages, temperature=0.0, structured_output=True, json_schema=schema)


async def _via_chat_optimized(svc, schema):
    return await svc.chat_optimized(
        "agent", "give json", "s1", temperature=0.0, structured_output=True, json_schema=schema
    )


_PATHS = pytest.mark.parametrize("ask", [_via_chat, _via_chat_optimized], ids=["chat", "chat_optimized"])


@pytest.mark.asyncio
@_PATHS
async def test_requests_differing_only_in_schema_do_not_share_a_reply(service, ask):
    one = await ask(service, _SCHEMA)
    two = await ask(service, _OTHER)

    assert (one.content, two.content) == ("first answer", "second answer")


@pytest.mark.asyncio
@_PATHS
async def test_the_same_schema_in_another_key_order_reuses_the_reply(service, ask):
    one = await ask(service, _SCHEMA)
    two = await ask(service, _REORDERED)

    assert (one.content, two.content) == ("first answer", "first answer")
    assert two.cached is True


@pytest.mark.asyncio
@_PATHS
async def test_a_schema_with_no_json_form_is_answered_but_never_reused(service, ask):
    schema = {"type": object}

    one = await ask(service, schema)
    two = await ask(service, schema)

    assert (one.content, two.content) == ("first answer", "second answer")


def test_the_key_ignores_schema_key_order_and_follows_its_content():
    assert _key(options={"json_schema": _SCHEMA}) == _key(options={"json_schema": _REORDERED})
    keys = {_key(options={"json_schema": schema}) for schema in (_SCHEMA, _OTHER, None)}
    assert len(keys) == 3
    assert _key() == _key(options=None)


def test_requests_for_different_providers_get_different_keys():
    assert _key(provider="ollama") != _key(provider="openai")


async def _ask_by_name(svc, provider_name):
    return await svc.chat([{"role": "user", "content": "hello"}], provider_name=provider_name, temperature=0.0)


@pytest.mark.asyncio
async def test_chat_requests_naming_different_providers_do_not_share_a_reply(service):
    named = {}
    for name in ("ollama", "openai"):
        reply = LLMResponse(content=f"from {name}", model="m", provider=name)
        named[name] = MagicMock(
            provider_name=name,
            chat_completion=AsyncMock(return_value=reply),
            answers_with=lambda _request: ("m", ""),
        )

    async def resolve(provider_name=None, conversation_id=None):
        return named[provider_name]

    service._registry.get_provider_for_request = resolve

    one = await _ask_by_name(service, "ollama")
    two = await _ask_by_name(service, "openai")

    assert (one.content, two.content) == ("from ollama", "from openai")


@pytest.mark.asyncio
async def test_two_names_that_resolve_to_one_provider_share_a_reply(service):
    one = await _ask_by_name(service, "first name")
    two = await _ask_by_name(service, "second name")

    assert (one.content, two.content, two.cached) == ("first answer", "first answer", True)
