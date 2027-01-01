# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A named provider that is not registered, held or buildable is refused with the reason, not swapped (#23844)."""

from __future__ import annotations

import copy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from agents.failsafe_models import failsafe_call
from api.chat_compare import _parse_provider_model, _resolve_provider, _split_unknown
from autobot_shared import llm_provider_names
from autobot_shared.llm_provider_names import ProviderRefusal, ProviderRefused, raised_refusal, shown_refusal
from autobot_shared.plugin_attribution import registering_for_plugin
from autobot_shared.plugin_sdk.base import PluginRegistry, PluginStatus
from autobot_shared.plugin_sdk.lifecycle import reverse_registrations
from autobot_shared.status_enums import LLMProvider
from llm_shared.fallback_chain import FallbackChain, FallbackChainManager
from llm_shared.model_fallback_coordinator import ModelFallbackCoordinator, _FallbackRun
from llm_shared.models import LLMRequest
from llm_shared.provider_egress import switch_refusal
from llm_shared.provider_registry import ProviderRegistry
from llm_shared.run_credentials import RunCredentialContext, set_run_credentials
from services.llm_default_route import default_route, llm_failure_text, stream_failure, user_error_text


class _Provider:
    def __init__(self, name: str) -> None:
        self.provider_name = name

    async def is_available(self) -> bool:
        return True

    def get_stats(self) -> dict:
        return {}


def _registry(*names: str) -> ProviderRegistry:
    registry = ProviderRegistry()
    for name in names or ("ollama",):
        registry.register(_Provider(name))
    return registry


async def _chosen(registry: ProviderRegistry, **asked) -> str | None:
    provider = await registry.get_provider_for_request(**asked)
    return provider.provider_name if provider else None


@pytest.mark.asyncio
async def test_a_named_provider_that_is_not_registered_is_refused_with_its_setting(caplog) -> None:
    registry = _registry()

    assert await _chosen(registry, provider_name="openai") is None
    assert "openai is not registered" in caplog.text
    assert "No provider registered for this request" not in caplog.text
    reason = await switch_refusal(registry, "openai")
    assert "openai is not registered (OPENAI_API_KEY registers it; " in reason and "restart" in reason


@pytest.mark.asyncio
async def test_the_refusal_holds_after_a_restart_that_forgot_the_package(monkeypatch) -> None:
    plugin = SimpleNamespace(status=PluginStatus.ENABLED)
    monkeypatch.setitem(PluginRegistry._plugins, "restart-pkg", plugin)
    before = _registry()
    with registering_for_plugin("restart-pkg"):
        before.register(_Provider("theirs"))
    assert await _chosen(before, provider_name="theirs") == "theirs"
    reverse_registrations("restart-pkg")
    # a new process knows only the names this base holds
    fresh = {name: name for name in llm_provider_names._OUR_NAMES}
    monkeypatch.setattr(llm_provider_names, "_KNOWN_NAMES", fresh)

    after = _registry()

    assert await _chosen(after, provider_name="theirs") is None
    assert "'theirs' is not a registered provider" in after.refusal_for("theirs")
    raised = raised_refusal(stream_failure(after.refusal_for("theirs")))
    assert "the named provider is not a registered provider" in raised and "theirs" not in raised


@pytest.mark.asyncio
async def test_a_run_with_its_own_credentials_is_not_refused() -> None:
    registry = _registry()
    planted = {"api_key": "planted"}  # pragma: allowlist secret
    set_run_credentials(RunCredentialContext(provider_credentials={"openai": planted}))
    try:
        assert registry.refusal_for("openai") is None
        assert await _chosen(registry, provider_name="openai") == "openai"
    finally:
        set_run_credentials(None)


@pytest.mark.asyncio
async def test_a_request_that_names_none_is_answered_as_before() -> None:
    registry = _registry()
    registry.set_fallback_chain(["openai", "ollama"])

    assert await _chosen(registry) == "ollama"


@pytest.mark.asyncio
@pytest.mark.parametrize("operator_configured", [True, False])
async def test_only_an_operator_chain_takes_an_unregistered_provider_elsewhere(operator_configured) -> None:
    chains = FallbackChainManager()
    chains.register_chain(FallbackChain("planted-model", ["local-model"], "openai", ["ollama"], operator_configured))

    route = await default_route(None, _registry(), chains, provider_name="openai", model_name="planted-model")

    expected = ("ollama", "local-model") if operator_configured else ("openai", "planted-model")
    assert (route.provider_name, route.model_name) == expected


def test_a_shipped_chain_skips_a_hop_that_is_not_registered_and_an_operator_chain_keeps_it() -> None:
    chains = FallbackChainManager()
    chains.skip_unregistered(_registry().can_reach)
    chains.register_chain(FallbackChain("shipped", ["a", "b"], "openai", ["openai", "ollama"]))
    chains.register_chain(FallbackChain("written", ["c"], "ollama", ["openai"], True))

    assert chains.get_next_fallback("shipped") == ("b", "ollama")
    assert chains.get_next_fallback("written") == ("c", "openai")


def test_a_fallback_manager_built_without_reachability_skips_no_hop() -> None:
    chains = FallbackChainManager.__new__(FallbackChainManager)
    chains._chains = {}
    chains.register_chain(FallbackChain("shipped", ["a"], "openai", ["openai"]))

    assert chains.get_next_fallback("shipped") == ("a", "openai")


@pytest.mark.asyncio
async def test_the_old_name_means_the_registered_one() -> None:
    registry = _registry("ollama", "nous")
    registry.set_conversation_provider("c1", "nous_portal")

    assert await _chosen(registry, provider_name="nous_portal") == "nous"
    assert await _chosen(registry, conversation_id="c1") == "nous"
    assert (await registry.get_provider("nous_portal")).provider_name == "nous"


def test_an_old_name_with_no_successor_is_told_what_to_change() -> None:
    reason = _registry().refusal_for("lmstudio")

    assert "'lmstudio' is not a registered provider" in reason
    assert "AUTOBOT_LLM_PROVIDER" in reason and reason.endswith("in its place")


@pytest.mark.asyncio
@pytest.mark.parametrize("given, asked", [("nous", "nous"), ("nous", "nous_portal"), ("nous_portal", "nous")])
async def test_a_runs_nous_credentials_build_under_either_name(given, asked) -> None:
    registry = _registry("ollama")
    planted = {"api_key": "planted"}  # pragma: allowlist secret
    set_run_credentials(RunCredentialContext(provider_credentials={given: planted}))
    try:
        assert registry.refusal_for(asked) is None
        assert await _chosen(registry, provider_name=asked) == "nous"
    finally:
        set_run_credentials(None)


@pytest.mark.asyncio
async def test_run_credentials_that_cannot_build_a_provider_refuse_it() -> None:
    registry = _registry("ollama", "lmstudio")
    planted = {"api_key": "planted-value"}  # pragma: allowlist secret
    set_run_credentials(RunCredentialContext(provider_credentials={"lmstudio": planted}))
    try:
        assert await _chosen(registry, provider_name="lmstudio") is None
        reason = registry.refusal_for("lmstudio")
        assert "lmstudio cannot be built" in reason and "provider_credentials" in reason
        assert "planted-value" not in reason
    finally:
        set_run_credentials(None)


def test_a_refusal_does_not_echo_text_outside_the_safe_characters() -> None:
    reason = _registry().refusal_for("<b>not a name</b>")

    assert "the named provider is not a registered provider" in reason
    assert "<b>" not in reason


@pytest.mark.asyncio
async def test_the_coordinator_skips_an_operator_hop_a_request_cannot_name(caplog) -> None:
    chains = FallbackChainManager()
    chains.register_chain(FallbackChain("planted", ["first", "second"], "ollama", ["lmstudio", "ollama"], True))
    run = _FallbackRun(LLMRequest(messages=[{"role": "user", "content": "hi"}], model_name="planted"))
    store = SimpleNamespace(is_degraded=AsyncMock(return_value=False))
    module = "llm_shared.model_fallback_coordinator"

    with patch(f"{module}.get_fallback_chain_manager", return_value=chains):
        with patch(f"{module}.get_degradation_store", return_value=store):
            hop = await ModelFallbackCoordinator._next_usable_hop(run)

    assert (hop.model, hop.provider) == ("second", "ollama")
    assert "'lmstudio', which a request cannot name" in caplog.text


@pytest.mark.parametrize(
    "spec, expected",
    [
        ("llama3:8b", ("", "llama3:8b")),
        ("hf.co/some/model:Q4", ("", "hf.co/some/model:Q4")),
        ("meta-llama/llama-3", ("", "meta-llama/llama-3")),
        ("openai/gpt-4", ("openai", "gpt-4")),
        ("nous_portal/m", ("nous_portal", "m")),
        ("lmstudio/m", ("lmstudio", "m")),
        ("mine/m", ("mine", "m")),
        ("ollama", ("ollama", "")),
    ],
)
def test_a_compare_spec_names_a_provider_only_by_a_providers_name(spec, expected) -> None:
    with patch("llm_shared.get_provider_registry", return_value=_registry("ollama", "mine")):
        assert _parse_provider_model(spec) == expected


@pytest.mark.asyncio
async def test_compare_refuses_a_named_provider_that_is_not_registered() -> None:
    request = LLMRequest(messages=[{"role": "user", "content": "hi"}], model_name="gpt-4")

    with patch("llm_shared.get_provider_registry", return_value=_registry()):
        provider, error = await _resolve_provider("openai/gpt-4", request)

    assert provider is None and "openai is not registered" in error and "restart" in error


def test_only_a_refusal_of_ours_reaches_the_person() -> None:
    refusal = _registry().refusal_for("openai")
    raised = stream_failure(refusal)

    assert user_error_text(refusal) == refusal
    assert isinstance(raised, ProviderRefused)
    assert raised_refusal(raised) == llm_failure_text(raised) == refusal
    look_alike = "No language model provider is available: planted internal detail"
    assert shown_refusal(look_alike) is None and raised_refusal(stream_failure(look_alike)) is None
    assert "planted" not in user_error_text(look_alike)


def test_a_raised_refusal_repeats_only_names_this_process_knows() -> None:
    registry = _registry()
    known = raised_refusal(stream_failure(registry.refusal_for("openai")))
    assert known == registry.refusal_for("openai")
    original = registry.refusal_for("openai")
    copied = copy.deepcopy(original)
    assert type(copied) is ProviderRefusal and copied == known
    assert copied.facts == original.facts

    unknown = raised_refusal(stream_failure(registry.refusal_for("planted-name")))

    assert "planted-name" not in unknown
    assert "the named provider is not a registered provider" in unknown and "one of: " in unknown


def test_every_provider_name_of_the_enum_is_one_of_ours() -> None:
    assert {provider.value for provider in LLMProvider} <= llm_provider_names._OUR_NAMES


def test_ollama_that_is_not_registered_names_no_setting() -> None:
    reason = _registry("mine").refusal_for("ollama")

    assert "ollama is not registered: it needs no key" in reason


@pytest.mark.parametrize("name", ["local", "azure", "custom", "transformers"])
def test_a_name_no_provider_registers_under_is_explained(name) -> None:
    assert f"'{name}' " in _registry().refusal_for(name)


@pytest.mark.parametrize("configured", ["local", "openai", "mine"])
def test_the_failsafe_names_the_configured_provider_even_when_it_cannot_be_had(configured) -> None:
    assert failsafe_call("hosted-model", configured)["provider_name"] == configured


def test_a_qualified_spec_of_a_provider_nothing_registers_is_refused_not_read_as_a_model() -> None:
    specs = ["mine/model", "ollama/llama3", "llama3:8b"]
    with patch("llm_shared.get_provider_registry", return_value=_registry("ollama")):
        asked, errors = _split_unknown(specs, True)
        unqualified, none = _split_unknown(specs, False)

    assert asked == ["ollama/llama3", "llama3:8b"]
    assert len(errors) == 1 and "mine/model" in errors[0] and "not a registered provider" in errors[0]
    assert unqualified == specs and none == []


def test_a_streamed_compare_refusal_does_not_repeat_a_name_the_server_does_not_know() -> None:
    with patch("llm_shared.get_provider_registry", return_value=_registry("ollama")):
        _, errors = _split_unknown(["planted-caller-name/model"], True)

    reason = json.loads(errors[0].removeprefix("data: "))["error"]
    assert "planted-caller-name" not in reason
    assert "the named provider is not a registered provider" in reason
