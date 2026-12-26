# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The runtime provider switch is shared by every worker and followed by default requests (#23730)."""

import asyncio
from types import SimpleNamespace

import pytest

from llm_shared.fallback_chain import FallbackChain, FallbackChainManager
from llm_shared.models import LLMRequest, LLMResponse
from llm_shared.run_credentials import RunCredentialContext, set_run_credentials
from llm_shared.types import ProviderType
from services import llm_default_route, llm_provider_switch
from services.llm_provider_switch import SWITCH_KEY, SWITCH_NOT_SAVED, SWITCH_UNREADABLE, SharedSwitchStore
from testkit.real_llm_service import load_real_llm_service

_MESSAGES = [{"role": "user", "content": "hello"}]


def _redis(data: dict, *, down: bool = False) -> SimpleNamespace:
    async def get(key):
        if down:
            raise ConnectionError("redis down")
        return data.get(key)

    async def put(key, value):
        data[key] = value

    async def delete(key):
        data.pop(key, None)

    return SimpleNamespace(get=get, set=put, delete=delete)


def _store(client) -> SharedSwitchStore:
    async def factory():
        return client

    return SharedSwitchStore(client_factory=factory)


def _provider(name: str, calls: list, error: str | None = None) -> SimpleNamespace:
    async def chat_completion(request):
        calls.append((name, request.model_name))
        return LLMResponse(content="" if error else name, model=request.model_name or "", provider=name, error=error)

    async def stream_completion(request):
        calls.append((name, request.model_name))
        yield name

    return SimpleNamespace(provider_name=name, chat_completion=chat_completion, stream_completion=stream_completion)


def _registry(*, down=(), errors=None) -> SimpleNamespace:
    """``alpha`` is the default; like the real registry, a named provider that is down falls through to it."""
    calls: list = []
    providers = {n: _provider(n, calls, (errors or {}).get(n)) for n in ("alpha", "beta", "gamma")}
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
        get_provider_by_name=providers.get,
    )


def _chains(*chains: FallbackChain) -> FallbackChainManager:
    manager = FallbackChainManager.__new__(FallbackChainManager)
    manager._chains = {}
    for chain in chains:
        manager.register_chain(chain)
    return manager


@pytest.fixture
def module(monkeypatch):
    mod = load_real_llm_service()
    monkeypatch.setattr(mod, "get_fallback_chain_manager", lambda: _chains())
    return mod


def _service(module, registry, data, *, down=False):
    return module.LLMService(registry=registry, switch_store=_store(_redis(data, down=down)))


def _ask(service, **kwargs) -> LLMResponse:
    return asyncio.run(service.chat(_MESSAGES, use_cache=False, **kwargs))


async def _text(service, **kwargs) -> str:
    return "".join([chunk async for chunk in service.stream(_MESSAGES, **kwargs)])


def _switch(service, provider="beta", model=""):
    assert asyncio.run(service.switch_provider(provider, model=model))["success"]


def test_a_switch_is_followed_by_another_instance_and_survives_a_new_one(module):
    data, registry = {}, _registry()
    _switch(_service(module, registry, data))

    assert _ask(_service(module, registry, data)).provider == "beta"
    assert asyncio.run(_text(_service(module, registry, data))) == "beta"


def test_clearing_the_switch_returns_to_the_default(module):
    data, registry = {}, _registry()
    service = _service(module, registry, data)
    _switch(service)
    asyncio.run(_service(module, registry, data).clear_provider_switch())

    assert SWITCH_KEY not in data
    assert _ask(service).provider == "alpha"


@pytest.mark.parametrize("stored", [None, "not json"], ids=["redis-down", "corrupt"])
def test_an_unreadable_setting_fails_a_default_request(module, stored):
    registry = _registry()
    data = {} if stored is None else {SWITCH_KEY: stored}
    service = _service(module, registry, data, down=stored is None)

    assert _ask(service).error == SWITCH_UNREADABLE
    with pytest.raises(RuntimeError, match="could not be read"):
        asyncio.run(_text(service))
    assert registry.calls == []


def test_no_redis_client_counts_as_unreadable(module):
    registry = _registry()
    service = module.LLMService(registry=registry, switch_store=_store(None))

    assert _ask(service).error == SWITCH_UNREADABLE
    assert registry.calls == []


def test_a_switch_that_cannot_be_saved_raises(module):
    service = module.LLMService(registry=_registry(), switch_store=_store(None))

    with pytest.raises(llm_provider_switch.SwitchStoreUnavailable, match=SWITCH_NOT_SAVED[:30]):
        asyncio.run(service.switch_provider("beta"))


def test_an_unknown_provider_is_refused_at_switch_time(module):
    data: dict = {}
    result = asyncio.run(_service(module, _registry(), data).switch_provider("delta"))

    assert result["success"] is False and data == {}


def test_an_unavailable_switched_provider_fails_the_request(module):
    registry = _registry(down=("beta",))
    service = _service(module, registry, {})
    _switch(service)

    assert _ask(service).error == llm_default_route.switched_unavailable("beta")
    with pytest.raises(RuntimeError, match="not available"):
        asyncio.run(_text(service))
    assert registry.calls == []


def test_only_an_operator_chain_of_the_switched_provider_takes_over(module, monkeypatch):
    registry = _registry(down=("beta",))
    service = _service(module, registry, {})
    _switch(service)
    chain = FallbackChain("beta", ["g-model"], None, ["gamma"], operator_configured=True)
    monkeypatch.setattr(module, "get_fallback_chain_manager", lambda: _chains(chain))

    assert _ask(service).provider == "gamma"
    assert registry.calls == [("gamma", "g-model")]


def test_a_built_in_chain_does_not_move_a_rate_limited_switched_request(module, monkeypatch):
    registry = _registry(errors={"beta": "429 rate limit exceeded"})
    service = _service(module, registry, {})
    _switch(service, model="b-model")
    chain = FallbackChain("b-model", ["g-model"], None, ["gamma"])
    monkeypatch.setattr(module, "get_fallback_chain_manager", lambda: _chains(chain))

    response = _ask(service)

    assert "no fallback from it to gamma" in response.error
    assert registry.calls == [("beta", "b-model")]


@pytest.mark.parametrize(
    ("kwargs", "sent"),
    [
        pytest.param({}, ("beta", "b-model"), id="no-model"),
        pytest.param({"model_name": "mine"}, ("beta", "mine"), id="caller-model"),
        pytest.param({"provider_name": "gamma"}, ("gamma", None), id="explicit-provider"),
    ],
)
def test_the_switch_model_goes_only_with_the_switched_provider(module, kwargs, sent):
    registry = _registry()
    service = _service(module, registry, {})
    _switch(service, model="b-model")

    _ask(service, **kwargs)

    assert registry.calls == [sent]


def test_an_explicit_provider_does_not_need_the_setting(module):
    service = _service(module, _registry(), {}, down=True)

    assert _ask(service, provider_name="gamma").provider == "gamma"


def test_a_pinned_conversation_and_a_run_with_its_own_keys_are_unaffected(module):
    registry = _registry()
    registry.pins["conv"] = "gamma"
    service = _service(module, registry, {})
    _switch(service)

    assert _ask(service, conversation_id="conv").provider == "gamma"

    set_run_credentials(RunCredentialContext({"alpha": {"api_key": "x"}}))
    try:
        assert _ask(service).provider == "alpha"
    finally:
        set_run_credentials(None)


def test_a_cached_reply_of_the_default_is_not_served_after_a_switch(module):
    entries: dict = {}

    async def get(key):
        return entries.get(key)

    async def put(key, value):
        entries[key] = value

    service = _service(module, _registry(), {})
    service._response_cache = SimpleNamespace(
        generate_cache_key=lambda **parts: str(parts["provider"]), get=get, set=put
    )
    ask = lambda: asyncio.run(service.chat(_MESSAGES, temperature=0.0))  # noqa: E731

    assert ask().provider == "alpha"
    _switch(service)

    assert ask().provider == "beta"
    assert set(entries) == {"alpha", "beta"}


def test_the_status_reports_the_switch_the_default_and_an_unreadable_setting(module):
    data, registry = {}, _registry()
    service = _service(module, registry, data)
    assert asyncio.run(service.get_active_provider())["active_provider"] == "alpha"

    _switch(_service(module, registry, data))
    statuses = asyncio.run(service.get_all_provider_status())

    assert [n for n, s in statuses.items() if s["active"]] == ["beta"]
    broken = asyncio.run(_service(module, registry, data, down=True).get_active_provider())
    assert broken == {"active_provider": "", "switched": False, "switch_error": SWITCH_UNREADABLE}


def _request(provider=None, model=None) -> LLMRequest:
    return LLMRequest(messages=_MESSAGES, provider=provider, model_name=model)


def _shared(monkeypatch, data, *, down=False):
    monkeypatch.setattr(llm_provider_switch, "_SHARED", _store(_redis(data, down=down)))


def test_a_registry_caller_is_held_to_the_switched_provider(monkeypatch):
    data = {SWITCH_KEY: '{"provider": "beta", "model": "b-model"}'}
    _shared(monkeypatch, data)
    request = _request(ProviderType.OLLAMA, "turn-model")
    registry, failure = asyncio.run(llm_default_route.route_request(_registry(), request, named_model=None))

    selected = asyncio.run(registry.get_provider_for_request(request=request))

    assert failure is None and selected.provider_name == "beta"
    assert (request.provider, request.model_name) == (None, "b-model")
    assert asyncio.run(registry.get_provider_for_request(provider_name="gamma")) is None


def test_a_registry_caller_fails_when_the_setting_is_unreadable(monkeypatch):
    _shared(monkeypatch, {}, down=True)

    _, failure = asyncio.run(llm_default_route.route_request(_registry(), _request(), named_model=None))

    assert failure == SWITCH_UNREADABLE


@pytest.mark.parametrize(
    ("data", "down", "allowed"),
    [
        pytest.param({}, False, True, id="no-switch"),
        pytest.param({SWITCH_KEY: '{"provider": "ollama"}'}, False, True, id="same-provider"),
        pytest.param({SWITCH_KEY: '{"provider": "beta"}'}, False, False, id="switched-away"),
        pytest.param({}, True, False, id="unreadable"),
    ],
)
def test_the_chat_failover_stays_put_when_switched_away(monkeypatch, data, down, allowed):
    _shared(monkeypatch, data, down=down)

    assert asyncio.run(llm_default_route.switch_allows("ollama")) is allowed
