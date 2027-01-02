# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The response-cache key is the request as it will be sent, and one rule covers both paths (#23828)."""

from __future__ import annotations

import dataclasses
from unittest.mock import AsyncMock, MagicMock

import pytest

import services.llm_response_cache_mixin as mixin_mod
from autobot_shared.ssot_config import config
from llm_shared.models import LLMRequest, LLMResponse
from llm_shared.types import LLMType
from testkit.real_llm_cache import load_real_llm_cache
from testkit.real_llm_service import load_real_llm_service

mod = load_real_llm_service()
cache_mod = load_real_llm_cache()

_MESSAGES = [{"role": "user", "content": "hi"}]


class _Provider:
    """Answers with its own name, the model asked for and a call number."""

    def __init__(self, name: str) -> None:
        self.provider_name = name
        self.calls = 0
        self.rate_limited: set = set()
        self.fallback_used = False

    def answers_with(self, request: LLMRequest) -> tuple:
        return (request.model_name or "default", "")

    async def chat_completion(self, request: LLMRequest) -> LLMResponse:
        self.calls += 1
        if request.model_name in self.rate_limited:
            return LLMResponse(content="", provider=self.provider_name, error="429 too many requests")
        content = f"{self.provider_name}:{request.model_name}:{self.calls}"
        return LLMResponse(content=content, model="m", provider=self.provider_name, fallback_used=self.fallback_used)


class _Registry:
    """An explicit provider wins, then the conversation's pin, then ``alpha``."""

    def __init__(self) -> None:
        self.providers = {name: _Provider(name) for name in ("alpha", "beta", "vllm")}
        self.pins: dict = {}

    async def get_provider_for_request(self, provider_name=None, conversation_id=None):
        return self.providers[provider_name or self.pins.get(conversation_id, "alpha")]

    def get_provider_by_name(self, name):
        return self.providers[name]


@pytest.fixture
def service(monkeypatch):
    monkeypatch.setattr(cache_mod, "get_async_redis_client", AsyncMock(return_value=None))
    monkeypatch.setattr(mixin_mod, "CachedResponse", cache_mod.CachedResponse)
    monkeypatch.setattr(mod, "build_optimized_system_prompt", AsyncMock(return_value="sys"))
    monkeypatch.setattr(mod, "vllm_default_model", lambda: "m")
    monkeypatch.setattr(mod, "chat_budget_refusal", AsyncMock(return_value=None))
    svc = mod.LLMService(registry=_Registry())
    svc._response_cache = cache_mod.LLMResponseCache(memory_cache_max_size=20, redis_ttl=60)
    svc._track_usage = AsyncMock()
    return svc


async def _ask(svc, **fields):
    return await svc.chat(_MESSAGES, **{"temperature": 0.0, **fields})


@pytest.mark.asyncio
async def test_conversations_pinned_to_different_providers_do_not_share_a_reply(service):
    service._registry.pins = {"one": "alpha", "two": "beta"}

    one = await _ask(service, conversation_id="one")
    two = await _ask(service, conversation_id="two")
    again = await _ask(service, conversation_id="two")

    assert (one.content, two.content) == ("alpha:None:1", "beta:None:1")
    assert (again.content, again.cached, again.provider) == ("beta:None:1", True, "beta")


@pytest.mark.asyncio
async def test_a_fallback_models_reply_is_not_served_for_the_original_once_it_recovers(service, monkeypatch):
    chain = MagicMock(get_next_fallback=MagicMock(return_value=("backup", None)))
    monkeypatch.setattr(mod, "get_fallback_chain_manager", lambda: chain)
    alpha = service._registry.providers["alpha"]
    alpha.rate_limited = {"main"}

    during = await _ask(service, model_name="main")
    alpha.rate_limited = set()
    after = await _ask(service, model_name="main")

    assert (during.content, after.content) == ("alpha:backup:2", "alpha:main:3")


@pytest.mark.asyncio
async def test_a_reply_the_provider_marks_as_a_fallback_is_not_stored(service):
    service._registry.providers["alpha"].fallback_used = True

    one = await _ask(service)
    two = await _ask(service)

    assert (one.content, two.content) == ("alpha:None:1", "alpha:None:2")


@pytest.mark.asyncio
async def test_an_explicit_token_limit_and_the_same_default_do_not_share_a_reply(service):
    default = await _ask(service, llm_type=LLMType.CLASSIFICATION)
    explicit = await _ask(service, llm_type=LLMType.CLASSIFICATION, max_tokens=256)

    assert (default.content, explicit.content) == ("alpha:None:1", "alpha:None:2")


async def _via_chat(svc, **fields):
    return await _ask(svc, **fields)


async def _via_chat_optimized(svc, **fields):
    return await svc.chat_optimized("agent", "hi", "s1", **{"temperature": 0.0, **fields})


_REFUSED = {
    "off_switch": {},
    "temperature": {"temperature": 0.9},
    "stream": {"stream": True},
    "tools": {"tool_choice": "auto"},
    "raw_options": {"metadata": {"api_kwargs": {"reasoning_effort": "high"}}},
}


@pytest.mark.asyncio
@pytest.mark.parametrize("ask", [_via_chat, _via_chat_optimized], ids=["chat", "chat_optimized"])
@pytest.mark.parametrize("rule", sorted(_REFUSED))
async def test_both_paths_obey_the_one_cacheability_rule(service, monkeypatch, ask, rule):
    if rule == "off_switch":
        monkeypatch.setattr(config, "llm_response_cache", False, raising=False)

    one = await ask(service, **_REFUSED[rule])
    two = await ask(service, **_REFUSED[rule])

    assert not one.cached and not two.cached
    assert one.content != two.content
    assert service._response_cache.size == 0


_CHANGES = {
    "messages": [{"role": "user", "content": "hi", "images": ["x"]}],
    "model_name": "other",
    "temperature": 0.1,
    "top_p": 0.5,
    "max_tokens": 7,
    "structured_output": True,
    "max_tokens_explicit": True,
    "frequency_penalty": 0.5,
    "presence_penalty": 0.5,
    "stop": ["x"],
    "json_schema": {"type": "object"},
    "llm_type": LLMType.CLASSIFICATION,
}


def _key(service, provider="alpha", **fields) -> str:
    request = LLMRequest(**{"messages": _MESSAGES, **fields})
    return service._response_key(request, service._registry.providers[provider])


def test_every_request_field_is_keyed_uncacheable_or_without_effect():
    groups = (
        mixin_mod._KEY_ARGUMENT_FIELDS,
        mixin_mod._KEY_OPTION_FIELDS,
        mixin_mod._KEY_DERIVED_FIELDS,
        mixin_mod._UNCACHEABLE_FIELDS,
        mixin_mod._NO_EFFECT_FIELDS,
    )
    listed = [name for group in groups for name in group]

    assert sorted(listed) == sorted(field.name for field in dataclasses.fields(LLMRequest))
    assert set(_CHANGES) == {*mixin_mod._KEY_ARGUMENT_FIELDS, *mixin_mod._KEY_OPTION_FIELDS}


@pytest.mark.parametrize("field", sorted(_CHANGES))
def test_a_change_in_a_keyed_field_changes_the_key(service, field):
    assert _key(service, **{field: _CHANGES[field]}) != _key(service)


@pytest.mark.parametrize("name", mixin_mod._KEYED_METADATA)
def test_a_metadata_option_a_provider_reads_changes_the_key(service, name):
    assert _key(service, metadata={name: "x"}) != _key(service)


def test_the_provider_changes_the_key_and_spend_metadata_does_not(service):
    assert _key(service, "beta") != _key(service)
    assert _key(service, metadata={"spend_attribution": {"user_id": "u"}}) == _key(service)


def _answers(provider, reason: str) -> None:
    async def _reply(request: LLMRequest) -> LLMResponse:
        provider.calls += 1
        return LLMResponse(content="half", model="m", provider=provider.provider_name, finish_reason=reason)

    provider.chat_completion = _reply


@pytest.mark.asyncio
async def test_a_cached_answer_carries_the_finish_reason_of_the_original(service):
    """#24603: a cut answer came back from the cache as ``stop``."""
    _answers(service._registry.providers["alpha"], "length")

    await _ask(service)
    again = await _ask(service)

    assert (again.cached, again.finish_reason) == (True, "length")


@pytest.mark.asyncio
async def test_an_answer_that_stopped_early_is_not_stored(service):
    _answers(service._registry.providers["alpha"], "incomplete")

    await _ask(service)
    again = await _ask(service)

    assert (again.cached, service._registry.providers["alpha"].calls) == (False, 2)


def test_a_stored_entry_without_a_finish_reason_is_read_as_unrecorded():
    cache = cache_mod.LLMResponseCache(memory_cache_max_size=1, redis_ttl=60)

    entry = cache._parse_cached_data(b'{"content": "old", "model": "m"}')

    assert (entry.content, entry.finish_reason) == ("old", None)


@pytest.mark.asyncio
async def test_a_hit_on_an_entry_without_a_finish_reason_says_unknown(service):
    await _ask(service)
    for entry in service._response_cache._memory_cache.values():
        entry.finish_reason = None

    again = await _ask(service)

    assert (again.cached, again.finish_reason) == (True, "unknown")
