# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the base keeps of a package runs as that package; what a package asks of the base runs as the base (#17459)."""

import asyncio
import functools
import inspect

import pytest

from autobot_shared import egress_allowlist, plugin_attribution
from autobot_shared.http_client_manager import HTTPClientManager
from autobot_shared.plugin_attribution import (
    attribute_methods,
    attributed,
    base_service,
    current_plugin,
    registering_for_plugin,
    reverse_recorded,
)
from autobot_shared.plugin_sdk.capabilities import (
    CapabilityChecker,
    CapabilityError,
    PluginCapability,
    set_grant_source,
)

_NAME = "cap_attr"


@pytest.fixture(autouse=True)
def _clean():
    CapabilityChecker().clear()
    egress_allowlist.reset_internal_origin_state()
    yield
    reverse_recorded(_NAME)
    egress_allowlist.reset_internal_origin_state()
    set_grant_source(None)
    CapabilityChecker().clear()


def _admit(*declared: PluginCapability) -> None:
    asyncio.run(CapabilityChecker().admit(_NAME, list(declared), trusted=True))


def _decorated(method):
    """A package's own decorator: it leaves ``__wrapped__``, as the base's wrapper does."""

    @functools.wraps(method)
    def call(*args, **kwargs):
        return method(*args, **kwargs)

    return call


def test_stored_callables_of_a_package_run_as_it() -> None:
    class Stored:
        @_decorated
        def decorated(self):
            return current_plugin()

        def plain(self):
            return current_plugin()

        async def call(self):
            return current_plugin()

        async def stream(self):
            yield current_plugin()
            yield current_plugin()

    held = attribute_methods(_NAME, Stored())
    once = dict(vars(held))
    assert vars(attribute_methods(_NAME, held)) == once  # wrapped once, however often it is asked
    assert held.decorated() == _NAME

    async def scenario():
        return held.plain(), await held.call(), [(item, current_plugin()) async for item in held.stream()]

    assert asyncio.run(scenario()) == (_NAME, _NAME, [(_NAME, None), (_NAME, None)])
    assert attributed(None, len) is len
    assert inspect.isasyncgenfunction(held.stream) and inspect.iscoroutinefunction(held.call)


def test_an_origin_source_of_a_package_runs_as_it_and_is_added_once() -> None:
    seen = []

    def source():
        seen.append(current_plugin())
        return []

    with registering_for_plugin(_NAME):
        egress_allowlist.register_internal_origin_source(source)
        egress_allowlist.register_internal_origin_source(source)
    egress_allowlist.static_internal_origins()

    assert seen == [_NAME]


@pytest.mark.parametrize("granted", [True, False])
def test_a_base_service_needs_its_capability_and_then_runs_as_the_base(granted) -> None:
    @base_service("llm:call", "chat")
    class Service:
        async def chat(self):
            plugin_attribution.require_capability("network:outbound", "reach the model")  # the base's own call
            return current_plugin()

    _admit(*([PluginCapability.LLM_CALL] if granted else []))

    async def scenario():
        with registering_for_plugin(_NAME):
            return await Service().chat()

    if granted:
        assert asyncio.run(scenario()) is None
    else:
        with pytest.raises(PermissionError):
            asyncio.run(scenario())


@pytest.mark.parametrize("through", ["get_session", "tracked_session"])
def test_the_session_is_not_handed_to_an_ungranted_package(through) -> None:
    _admit()

    async def scenario():
        with registering_for_plugin(_NAME):
            if through == "get_session":
                await HTTPClientManager().get_session()
            else:
                async with HTTPClientManager().tracked_session():
                    pass

    with pytest.raises(CapabilityError):
        asyncio.run(scenario())


def test_a_registration_with_no_checker_installed_loads_it(monkeypatch) -> None:
    monkeypatch.setattr(plugin_attribution, "_capability_gate", None)
    loaded = []

    def load() -> None:
        loaded.append(True)
        monkeypatch.setattr(plugin_attribution, "_capability_gate", lambda *a: None)

    monkeypatch.setattr(plugin_attribution, "_load_checker", load)

    plugin_attribution.require_capability("llm:call", "register", _NAME)
    assert loaded == [True]


def test_with_a_checker_that_cannot_be_loaded_it_is_refused(monkeypatch) -> None:
    monkeypatch.setattr(plugin_attribution, "_capability_gate", None)
    monkeypatch.setattr(plugin_attribution, "_load_checker", lambda: None)

    with pytest.raises(PermissionError):
        plugin_attribution.require_capability("llm:call", "register", _NAME)


def test_a_read_in_flight_does_not_give_back_a_revoked_grant() -> None:
    async def scenario():
        async def source(name, declared):
            CapabilityChecker().revoke_capabilities(name)
            return declared

        set_grant_source(source)
        await CapabilityChecker().admit(_NAME, [PluginCapability.KB_READ], trusted=False)

    asyncio.run(scenario())

    assert CapabilityChecker().get_granted_capabilities(_NAME) == []
