# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The built-in implementations of every connection point pass its contract (#23844).

The check a test runs here is the one any other implementation can be run through:
``CONTRACTS[point].check(implementation)`` returns None, or why it does not fill the point.
"""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest

from autobot_shared.plugin_sdk import PluginLoader
from autobot_shared.plugin_sdk.hooks import HookRegistry
from autobot_shared.plugin_sdk.point_catalog import (
    CHAT_TOOL,
    CONTRACTS,
    EVENT_HOOK,
    HTTP_ROUTES,
    KNOWLEDGE_FILE_TYPE,
    MODEL_PROVIDER,
    NOT_FIRED_HOOKS,
)
from autobot_shared.tool_sdk.registry import get_tool_registry
from module_connections import connections

_CORE_PLUGINS = Path(__file__).resolve().parents[1] / "plugins" / "core-plugins"
#: Filled through a registry, and for file types by several packages at once; not one module's target.
_REGISTRY_POINTS = {MODEL_PROVIDER, CHAT_TOOL, EVENT_HOOK, HTTP_ROUTES, KNOWLEDGE_FILE_TYPE}
_MODULE_POINTS = sorted(set(CONTRACTS) - _REGISTRY_POINTS)


@pytest.mark.parametrize("point", sorted(CONTRACTS))
def test_each_point_has_one_contract_naming_a_registry_that_exists(point) -> None:
    contract = CONTRACTS[point]
    module, _, name = contract.registry.partition(":")

    assert contract.point == point and contract.version == "1.0"
    assert isinstance(getattr(importlib.import_module(module), name), type)


@pytest.mark.parametrize("point", _MODULE_POINTS)
def test_the_installed_module_fills_the_point_as_the_contract_asks(point) -> None:
    assert CONTRACTS[point].check(connections.require(point)) is None


@pytest.mark.parametrize("point", _MODULE_POINTS)
def test_the_check_refuses_something_that_does_not_fill_the_point(point) -> None:
    assert CONTRACTS[point].check(object()) is not None


def test_the_built_in_file_types_pass() -> None:
    from file_type_registry import file_types

    types = file_types.types()

    assert types and all(CONTRACTS[KNOWLEDGE_FILE_TYPE].check(file_type) is None for file_type in types)
    assert file_types.refusals() == {}


def test_the_built_in_model_providers_pass() -> None:
    from llm_shared.ephemeral_providers import ephemeral_provider_classes

    classes = ephemeral_provider_classes()
    check = CONTRACTS[MODEL_PROVIDER].check

    assert classes
    assert {
        name: why for name, cls in classes.items() if (why := check(cls(settings={"model": "planted-model"})))
    } == {}


async def _started(name: str):
    loader = PluginLoader(plugin_dirs=[_CORE_PLUGINS])
    manifest = next(m for m in loader.discover_plugins() if m.name == name)
    plugin = await loader.load_plugin(manifest)
    assert plugin is not None
    await plugin.enable()
    return loader, plugin


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "tool"),
    [("image-generation-plugin", "generate_image"), ("video-generation-plugin", "generate_video")],
)
async def test_the_shipped_plugin_tools_pass(name, tool) -> None:
    loader, _plugin = await _started(name)
    try:
        assert CONTRACTS[CHAT_TOOL].check(get_tool_registry().get(tool)) is None
    finally:
        await loader.unload_plugin(name)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["logger-plugin", "kb-event-plugin"])
async def test_the_shipped_plugin_event_subscriptions_pass_and_are_fired(name) -> None:
    loader, _plugin = await _started(name)
    try:
        found = _subscriptions(name)

        assert found
        assert [why for pair in found if (why := CONTRACTS[EVENT_HOOK].check(pair))] == []
        assert not {hook for hook, _callback in found} & NOT_FIRED_HOOKS
    finally:
        await loader.unload_plugin(name)


def _subscriptions(plugin_name: str) -> list:
    registry = HookRegistry()
    return [
        (hook, entry["callback"])
        for hook, entries in registry._hooks.items()
        for entry in entries
        if entry["plugin_name"] == plugin_name
    ]
