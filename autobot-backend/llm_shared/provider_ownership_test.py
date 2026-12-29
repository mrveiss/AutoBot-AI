# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A package's model provider and call observer are gated and removed with the package (#23844)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from autobot_shared.plugin_attribution import record_reversal, registering_for_plugin
from autobot_shared.plugin_sdk import lifecycle
from autobot_shared.plugin_sdk.base import PluginRegistry, PluginStatus
from autobot_shared.plugin_sdk.hooks import is_package_running
from autobot_shared.plugin_sdk.lifecycle import reverse_registrations
from llm_shared.observability import registry as observers
from llm_shared.provider_egress import switch_refusal
from llm_shared.provider_registry import ProviderRegistry

PACKAGE = "owned-provider-pkg"


class _Provider:
    def __init__(self, name: str) -> None:
        self.provider_name = name

    async def is_available(self) -> bool:
        return True

    def get_stats(self) -> dict:
        return {}


@pytest.fixture
def package(monkeypatch):
    """A stand-in for the loaded package, whose status the test sets."""
    plugin = SimpleNamespace(status=PluginStatus.ENABLED)
    monkeypatch.setitem(PluginRegistry._plugins, PACKAGE, plugin)
    yield plugin
    reverse_registrations(PACKAGE)


def _registry() -> ProviderRegistry:
    registry = ProviderRegistry()
    registry.register(_Provider("base_one"))
    with registering_for_plugin(PACKAGE):
        registry.register(_Provider("theirs"))
    registry.set_fallback_chain(["base_one"])
    return registry


async def _chosen(registry, name=None, conversation=None):
    provider = await registry.get_provider_for_request(provider_name=name, conversation_id=conversation)
    return provider.provider_name if provider else None


@pytest.mark.asyncio
async def test_an_enabled_package_provider_is_given(package) -> None:
    registry = _registry()

    assert await _chosen(registry, "theirs") == "theirs"
    assert registry.refusal_for("theirs") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["disabled", "unloaded"])
async def test_the_chosen_provider_is_refused_and_no_other_takes_its_place(package, how) -> None:
    registry = _registry()
    registry.set_conversation_provider("c1", "theirs")
    if how == "disabled":
        package.status = PluginStatus.DISABLED
    else:
        reverse_registrations(PACKAGE)

    assert await _chosen(registry, "theirs") is None
    assert await _chosen(registry, conversation="c1") is None
    assert await registry.operator_candidates("theirs") == []
    assert await registry.get_provider("theirs") is None
    assert registry.get_provider_by_name("theirs") is None
    assert [entry["name"] for entry in registry.list_providers()] == ["base_one"]
    reason = await switch_refusal(registry, conversation_id="c1")
    assert PACKAGE in reason and "theirs" in reason


@pytest.mark.asyncio
async def test_a_request_that_chose_nothing_skips_a_held_provider(package) -> None:
    registry = _registry()
    registry.set_fallback_chain(["theirs", "base_one"])
    package.status = PluginStatus.DISABLED

    assert await _chosen(registry) == "base_one"


def test_unload_removes_the_entry(package) -> None:
    registry = _registry()

    reverse_registrations(PACKAGE)

    assert "theirs" not in registry._providers and "base_one" in registry._providers


@pytest.mark.parametrize("name", ["base_one", "openai", "nous", "nous_portal", "npu_pool"])
def test_a_package_cannot_take_a_name_that_is_the_bases(package, name) -> None:
    registry = _registry()

    with registering_for_plugin(PACKAGE), pytest.raises(PermissionError):
        registry.register(_Provider(name))


def test_a_package_cannot_remove_the_bases_provider(package) -> None:
    registry = _registry()

    with registering_for_plugin(PACKAGE), pytest.raises(PermissionError):
        registry.unregister("base_one")


class _Observer:
    def __init__(self) -> None:
        self.seen = 0

    async def on_request(self, request, metadata) -> None:
        self.seen += 1


@pytest.mark.asyncio
async def test_a_package_observer_is_told_only_while_the_package_runs(package, monkeypatch) -> None:
    monkeypatch.setattr(observers, "_registry", [])
    monkeypatch.setattr(observers, "_owners", {})
    theirs, ours = _Observer(), _Observer()
    with registering_for_plugin(PACKAGE):
        observers.register(theirs)
    observers.register(ours)

    await observers.notify_request(object(), {})
    package.status = PluginStatus.DISABLED
    await observers.notify_request(object(), {})

    assert (theirs.seen, ours.seen) == (1, 2)
    reverse_registrations(PACKAGE)
    assert observers._registry == [ours] and observers._owners == {}


class _AllAlike(_Observer):
    def __eq__(self, other) -> bool:
        return isinstance(other, _AllAlike)

    __hash__ = None


def test_an_observer_equal_to_the_packages_stays_when_the_package_leaves(package, monkeypatch) -> None:
    monkeypatch.setattr(observers, "_registry", [])
    monkeypatch.setattr(observers, "_owners", {})
    ours, theirs = _AllAlike(), _AllAlike()
    observers.register(ours)
    with registering_for_plugin(PACKAGE):
        observers.register(theirs)

    reverse_registrations(PACKAGE)

    assert len(observers._registry) == 1 and observers._registry[0] is ours


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["disabled", "unloaded"])
async def test_a_package_that_leaves_during_the_health_check_gives_no_provider(package, how) -> None:
    registry = ProviderRegistry()

    class _Leaving(_Provider):
        async def is_available(self) -> bool:
            if how == "disabled":
                package.status = PluginStatus.DISABLED
            else:
                reverse_registrations(PACKAGE)
            return True

    with registering_for_plugin(PACKAGE):
        registry.register(_Leaving("theirs"))

    assert await registry.get_provider("theirs") is None
    assert how == "disabled" or "theirs" not in registry._health_cache


def test_one_failed_removal_does_not_stop_the_others_or_leave_the_entry_active(package, monkeypatch) -> None:
    monkeypatch.setattr(lifecycle, "_cleanup_failures", {})
    registry = _registry()

    def broken(owner: str) -> None:
        raise RuntimeError("torn down")

    record_reversal(PACKAGE, broken)
    with registering_for_plugin("another-pkg"):
        reverse_registrations(PACKAGE)
    PluginRegistry._plugins.pop(PACKAGE)

    assert "theirs" not in registry._providers
    assert lifecycle.cleanup_failures() == {PACKAGE: "could not remove what it registered: RuntimeError"}
    assert not is_package_running(PACKAGE)
