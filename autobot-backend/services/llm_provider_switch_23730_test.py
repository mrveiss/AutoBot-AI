# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The runtime provider switch is shared by every worker and followed by default requests (#23730)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from llm_shared.fallback_chain import FallbackChain
from llm_shared.models import LLMRequest, LLMResponse
from llm_shared.run_credentials import RunCredentialContext, set_run_credentials
from llm_shared.types import ProviderType
from services import llm_default_route, llm_provider_switch
from services.llm_provider_switch import SWITCH_KEY, SWITCH_NOT_SAVED, SWITCH_UNREADABLE, SharedSwitchStore
from testkit.provider_switch_fakes import chains as _chains
from testkit.provider_switch_fakes import llm_service as _llm_service
from testkit.provider_switch_fakes import redis as _redis
from testkit.provider_switch_fakes import registry as _registry
from testkit.provider_switch_fakes import store as _store
from testkit.real_llm_service import load_real_llm_service

_MESSAGES = [{"role": "user", "content": "hello"}]


@pytest.fixture
def module(monkeypatch):
    mod = load_real_llm_service()
    monkeypatch.setattr(mod, "get_fallback_chain_manager", lambda: _chains())
    return mod


def _service(module, registry, data, *, down=False):
    return _llm_service(module, registry, switch_store=_store(_redis(data, down=down)))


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


@pytest.mark.parametrize(
    ("switch_model", "turn_model", "sent"),
    [
        pytest.param("x-model", "turn-model", "x-model", id="switch-model"),
        pytest.param("", "turn-model", None, id="provider-default"),
    ],
)
def test_a_switch_to_the_request_s_own_provider_still_sets_the_model(monkeypatch, switch_model, turn_model, sent):
    _shared(monkeypatch, {SWITCH_KEY: f'{{"provider": "ollama", "model": "{switch_model}"}}'})
    request = _request(ProviderType.OLLAMA, turn_model)

    asyncio.run(llm_default_route.route_request(_registry(), request, named_model=None))

    assert (request.provider, request.model_name) == (None, sent)


def test_a_switch_to_the_request_s_own_provider_still_takes_its_configured_fallback(monkeypatch):
    _shared(monkeypatch, {SWITCH_KEY: '{"provider": "ollama", "model": "o-model"}'})
    chain = FallbackChain("o-model", ["g-model"], None, ["gamma"], operator_configured=True)
    monkeypatch.setattr(llm_default_route, "get_fallback_chain_manager", lambda: _chains(chain))
    request = _request(ProviderType.OLLAMA, "turn-model")

    registry, failure = asyncio.run(
        llm_default_route.route_request(_registry(down=("ollama",)), request, named_model=None)
    )

    assert failure is None and request.model_name == "g-model"
    assert asyncio.run(registry.get_provider_for_request(request=request)).provider_name == "gamma"


@pytest.mark.parametrize("down", [(), ("beta",)], ids=["rate-limited", "unavailable"])
def test_a_chain_written_for_the_switched_provider_s_default_model_is_found(module, monkeypatch, down):
    registry = _registry(down=down, errors={"beta": "429 rate limit exceeded"}, default_models={"beta": "b-default"})
    service = _service(module, registry, {})
    _switch(service)
    chain = FallbackChain("b-default", ["g-model"], None, ["gamma"], operator_configured=True)
    monkeypatch.setattr(module, "get_fallback_chain_manager", lambda: _chains(chain))

    assert _ask(service).provider == "gamma"
    assert registry.calls[-1] == ("gamma", "g-model")


def test_the_shared_service_follows_whatever_store_the_process_has_now(module, monkeypatch):
    service = module.LLMService()

    for provider in ("beta", "gamma"):
        _shared(monkeypatch, {SWITCH_KEY: f'{{"provider": "{provider}"}}'})
        assert asyncio.run(service._switch.load()).provider == provider


def test_the_default_factory_asks_for_the_async_main_database(monkeypatch):
    factory = AsyncMock(return_value=_redis({SWITCH_KEY: '{"provider": "beta"}'}))
    monkeypatch.setattr(llm_provider_switch, "get_redis_client", factory)

    assert asyncio.run(SharedSwitchStore().load()).provider == "beta"
    factory.assert_awaited_once_with(async_client=True, database="main")


@pytest.mark.parametrize(
    ("data", "down", "served", "answered"),
    [
        pytest.param({}, False, True, "alpha", id="no-switch-falls-through-as-before"),
        pytest.param({SWITCH_KEY: '{"provider": "beta"}'}, False, False, "", id="switch"),
        pytest.param({SWITCH_KEY: '{"provider": "ollama"}'}, False, False, "", id="switch-to-ollama"),
        pytest.param({}, True, False, "", id="unreadable"),
    ],
)
def test_a_tied_call_with_ollama_down(module, data, down, served, answered):
    registry = _registry(down=("ollama",))
    service = _service(module, registry, data, down=down)

    reply = _ask(service, provider_name=llm_default_route.OLLAMA_ONLY, model_name="tag:1b")

    assert (not reply.error, reply.content) == (served, answered)
    assert [name for name, _ in registry.calls] == (["alpha"] if served else [])


def test_a_tied_call_stays_on_ollama_and_its_model_under_a_switch(module):
    registry = _registry()
    service = _service(module, registry, {SWITCH_KEY: '{"provider": "beta", "model": "b-model"}'})

    reply = _ask(service, provider_name=llm_default_route.OLLAMA_ONLY, model_name="tag:1b")

    assert reply.provider == "ollama" and registry.calls == [("ollama", "tag:1b")]


def test_a_tied_call_is_not_moved_by_an_operator_chain(module, monkeypatch):
    registry = _registry(errors={"ollama": "429 rate limit exceeded"})
    service = _service(module, registry, {SWITCH_KEY: '{"provider": "beta"}'})
    chain = FallbackChain("tag:1b", ["g-model"], None, ["gamma"], operator_configured=True)
    monkeypatch.setattr(module, "get_fallback_chain_manager", lambda: _chains(chain))

    reply = _ask(service, provider_name=llm_default_route.OLLAMA_ONLY, model_name="tag:1b")

    assert reply.error and registry.calls == [("ollama", "tag:1b")]


def test_a_pinned_conversation_s_registry_request_does_not_follow_the_switch(monkeypatch):
    _shared(monkeypatch, {SWITCH_KEY: '{"provider": "beta", "model": "b-model"}'})
    registry = _registry()
    registry.pins["c"] = "gamma"
    request = _request(None, "turn-model")
    request.metadata["conversation_id"] = "c"

    held, failure = asyncio.run(llm_default_route.route_request(registry, request, named_model=None))

    assert (held, failure, request.model_name) == (registry, None, "turn-model")
