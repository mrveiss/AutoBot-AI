# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Each caller of the provider switch outside ``LLMService`` uses it (#23730): removing its call fails here."""

import asyncio
import importlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

import llm_shared
from api import anthropic_compat, chat_compare, llm_providers, openai_compat
from api.schemas_code import ChatCompletionRequest
from chat_history import context_overflow, rolling_summary
from chat_workflow import compact_hook, llm_failover, planner_client
from code_intelligence.code_generation.generator import LLMCodeGenerator
from llm_shared.models import LLMRequest, LLMResponse
from llm_shared.types import ProviderType
from orchestration.orchestrator_legacy_api import _DeprecatedRequestMixin
from orchestrator import Orchestrator
from services import llm_default_route, llm_provider_switch
from services.llm_provider_switch import (
    SWITCH_KEY,
    SWITCH_NOT_SAVED,
    SWITCH_UNREADABLE,
    SwitchStoreUnavailable,
)
from testkit.provider_switch_fakes import redis, registry, store

_MESSAGES = [{"role": "user", "content": "hi"}]
_SWITCHED = {SWITCH_KEY: '{"provider": "beta", "model": "b-model"}'}


def _shared(monkeypatch, data, *, down=False):
    monkeypatch.setattr(llm_provider_switch, "_SHARED", store(redis(data, down=down)))


def _compat(monkeypatch, module, fake) -> None:
    """Point a compat module at *fake*, with its budget, fallback and response layers reduced to the dispatch."""

    async def dispatch(request, held):
        provider = await held.get_provider_for_request(request=request)
        return await provider.chat_completion(request)

    async def respond(llm_response, **_kwargs):
        return llm_response

    monkeypatch.setattr(module, "enforce_chat_budget", AsyncMock())
    monkeypatch.setattr(module, "get_provider_registry", lambda: fake)
    monkeypatch.setattr(module, "get_fallback_coordinator", lambda: SimpleNamespace(execute_with_fallback=dispatch))
    name = "_completion_json_response" if module is openai_compat else "_message_json_response"
    monkeypatch.setattr(module, name, respond)


def _openai_call():
    return openai_compat._complete_chat(ChatCompletionRequest(model="autobot-default", messages=_MESSAGES), None)


def _anthropic_call():
    body = anthropic_compat.AnthropicRequest(model="autobot-default", messages=_MESSAGES)
    return anthropic_compat._handle_messages(body, None)


_COMPAT = [pytest.param(openai_compat, _openai_call, id="openai"), pytest.param(anthropic_compat, _anthropic_call)]


@pytest.mark.parametrize(("module", "call"), _COMPAT)
def test_a_compat_endpoint_goes_to_the_switched_provider(monkeypatch, module, call):
    fake = registry()
    _shared(monkeypatch, _SWITCHED)
    _compat(monkeypatch, module, fake)

    assert asyncio.run(call()).provider == "beta"
    assert fake.calls == [("beta", "b-model")]


@pytest.mark.parametrize(("module", "call"), _COMPAT)
def test_a_compat_endpoint_answers_503_when_the_setting_cannot_be_read(monkeypatch, module, call):
    fake = registry()
    _shared(monkeypatch, {}, down=True)
    _compat(monkeypatch, module, fake)

    with pytest.raises(HTTPException) as raised:
        asyncio.run(call())

    assert (raised.value.status_code, raised.value.detail) == (503, SWITCH_UNREADABLE)
    assert fake.calls == []


def test_the_planner_asks_the_switched_provider(monkeypatch):
    fake = registry()
    _shared(monkeypatch, _SWITCHED)
    monkeypatch.setattr(planner_client, "get_provider_registry", lambda: fake)
    monkeypatch.setattr(planner_client, "record_response_usage", AsyncMock())

    assert asyncio.run(planner_client.PlannerLLMClient("turn-model", "s").generate("p", 0.1)) == "beta"
    assert fake.calls == [("beta", "b-model")]


@pytest.mark.parametrize(("data", "hops"), [({}, 1), (_SWITCHED, 0)], ids=["no-switch", "switched-away"])
def test_the_chat_failover_gate(monkeypatch, data, hops):
    fail_over = AsyncMock(return_value=None)
    _shared(monkeypatch, data)
    monkeypatch.setattr(llm_failover, "get_fallback_coordinator", lambda: SimpleNamespace(fail_over=fail_over))
    monkeypatch.setattr(llm_failover, "get_provider_registry", MagicMock())
    monkeypatch.setattr(llm_failover, "_build_request", lambda call: MagicMock())

    asyncio.run(llm_failover._recover(MagicMock(), MagicMock(), acted=False, held=False))

    assert fail_over.await_count == hops


def test_a_compare_spec_without_a_provider_follows_the_switch(monkeypatch):
    _shared(monkeypatch, _SWITCHED)
    monkeypatch.setattr(llm_shared, "get_provider_registry", registry)
    request = LLMRequest(messages=_MESSAGES, model_name="mine")

    provider, error = asyncio.run(chat_compare._resolve_provider("/mine", request))

    assert error is None and provider.provider_name == "beta" and request.model_name == "mine"


def _endpoint_service(monkeypatch, *, raising=None) -> SimpleNamespace:
    service = SimpleNamespace(
        switch_provider=AsyncMock(side_effect=raising), clear_provider_switch=AsyncMock(side_effect=raising)
    )
    monkeypatch.setattr(llm_providers, "get_llm_service", lambda: service)
    return service


def test_delete_switch_clears_it(monkeypatch):
    service = _endpoint_service(monkeypatch)

    response = asyncio.run(llm_providers.clear_llm_provider_switch(admin_check=True))

    assert response.status_code == 200
    service.clear_provider_switch.assert_awaited_once_with()
    routes = [r for r in llm_providers.router.routes if r.path == "/switch" and "DELETE" in r.methods]
    assert [r.endpoint for r in routes] == [llm_providers.clear_llm_provider_switch]


def test_post_switch_answers_503_when_it_cannot_be_saved(monkeypatch):
    _endpoint_service(monkeypatch, raising=SwitchStoreUnavailable(SWITCH_NOT_SAVED))

    with pytest.raises(HTTPException) as raised:
        asyncio.run(llm_providers.switch_llm_provider({"provider": "beta"}, admin_check=True))

    assert (raised.value.status_code, raised.value.detail) == (503, SWITCH_NOT_SAVED)


def test_delete_switch_answers_503_when_it_cannot_be_cleared(monkeypatch):
    _endpoint_service(monkeypatch, raising=SwitchStoreUnavailable(SWITCH_NOT_SAVED))

    with pytest.raises(HTTPException) as raised:
        asyncio.run(llm_providers.clear_llm_provider_switch(admin_check=True))

    assert (raised.value.status_code, raised.value.detail) == (503, SWITCH_NOT_SAVED)


def _summarizing(seen: list):
    """A ``ConversationSummarizer`` stand-in that records the gateway it was built with."""

    def build(gateway=None):
        seen.append(gateway)
        return SimpleNamespace(summarize_messages=AsyncMock(return_value="s"))

    return build


def test_the_compact_hook_summarises_through_ollama(monkeypatch):
    seen: list = []
    monkeypatch.setattr(context_overflow, "ConversationSummarizer", _summarizing(seen))

    asyncio.run(compact_hook._summarize_earlier(_MESSAGES, "turn-model", "s"))

    assert [g._provider_name for g in seen] == ["ollama"]
    assert isinstance(seen[0]._provider_name, llm_default_route.TiedProvider)


def test_the_rolling_summary_summarises_through_ollama(monkeypatch):
    seen: list = []
    lock = SimpleNamespace(acquire=AsyncMock(return_value=True), release=AsyncMock())
    monkeypatch.setattr(rolling_summary, "get_chat_async_redis", AsyncMock(return_value=MagicMock()))
    monkeypatch.setattr(rolling_summary, "_RefreshLock", lambda *_args: lock)
    monkeypatch.setattr(rolling_summary, "_refresh_locked", AsyncMock())
    monkeypatch.setattr(rolling_summary, "ConversationSummarizer", _summarizing(seen))

    asyncio.run(rolling_summary.refresh_summary("s", "turn-model"))

    assert [g._provider_name for g in seen] == ["ollama"]
    assert isinstance(seen[0]._provider_name, llm_default_route.TiedProvider)


def test_the_pinned_gateway_names_its_provider(monkeypatch):
    chat = AsyncMock()
    service = importlib.import_module("services.llm_service")  # the conftest stub or the real module
    monkeypatch.setattr(service, "get_llm_service", lambda: SimpleNamespace(chat=chat), raising=False)

    asyncio.run(llm_default_route.PinnedProviderChat("ollama").chat(messages=_MESSAGES, model_name="m"))

    chat.assert_awaited_once_with(provider_name="ollama", messages=_MESSAGES, model_name="m")


def _chat_double() -> AsyncMock:
    return AsyncMock(return_value=LLMResponse(content="ok", model="m", provider="ollama"))


def test_the_orchestrator_startup_probe_names_ollama():
    chat = _chat_double()

    ran = Orchestrator._validate_llm_model(SimpleNamespace(llm_service=SimpleNamespace(chat=chat)), "m")

    assert asyncio.run(ran) is True
    assert chat.await_args.kwargs["provider_name"] is llm_default_route.OLLAMA_ONLY


def test_the_orchestrator_simple_request_names_ollama():
    chat = _chat_double()
    owner = SimpleNamespace(llm_service=SimpleNamespace(chat=chat))

    asyncio.run(_DeprecatedRequestMixin._process_simple_request(owner, "q", "t", "m", None))

    assert chat.await_args.kwargs["provider_name"] is llm_default_route.OLLAMA_ONLY


def test_the_code_generator_names_ollama_for_its_ollama_model():
    chat = _chat_double()
    generator = LLMCodeGenerator(llm_client=SimpleNamespace(chat=chat))

    asyncio.run(generator._call_llm("system", "user"))

    assert chat.await_args.kwargs["provider_name"] is llm_default_route.OLLAMA_ONLY


def test_a_pinned_conversation_s_planner_call_does_not_follow_the_switch(monkeypatch):
    fake = registry()
    fake.pins["s"] = "gamma"
    _shared(monkeypatch, _SWITCHED)
    monkeypatch.setattr(planner_client, "get_provider_registry", lambda: fake)
    monkeypatch.setattr(planner_client, "configured_provider", lambda: ProviderType.OLLAMA)
    monkeypatch.setattr(planner_client, "record_response_usage", AsyncMock())

    asyncio.run(planner_client.PlannerLLMClient("turn-model", "s").generate("p", 0.1))

    assert fake.calls == [("ollama", "turn-model")]  # the configured provider, as with no switch


def test_the_planner_reports_a_switched_provider_it_cannot_get(monkeypatch):
    held = SimpleNamespace(get_provider_for_request=AsyncMock(return_value=None))
    refusal = AsyncMock(return_value=None)

    async def switched(_registry, request, **_kwargs):
        request.provider = None
        return held, None

    monkeypatch.setattr(planner_client, "get_provider_registry", MagicMock())
    monkeypatch.setattr(planner_client, "route_request", switched)
    monkeypatch.setattr(planner_client, "switch_refusal", refusal)

    with pytest.raises(RuntimeError, match="no provider available for planning"):
        asyncio.run(planner_client.PlannerLLMClient("turn-model", "s").generate("p", 0.1))

    assert refusal.await_args.args == (held, None)


def test_a_switched_registry_names_only_the_route_s_provider_as_refused():
    real = SimpleNamespace(operator_candidates=AsyncMock(return_value=[]))
    route = llm_default_route.DefaultRoute("beta", "b-model", "beta", frozenset(["beta"]))

    asyncio.run(route.view(real).operator_candidates())
    assert asyncio.run(route.view(real).operator_candidates("alpha")) == []

    real.operator_candidates.assert_awaited_once_with("beta", None, None)
