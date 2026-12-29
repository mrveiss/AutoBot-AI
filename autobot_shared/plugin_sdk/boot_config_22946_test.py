# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Boot loads each plugin with its persisted config, and a config that cannot be had never fails the plugin (#22946)."""

import asyncio
import types

import pytest

from autobot_shared.plugin_sdk import plugin_manager as pm_module
from autobot_shared.plugin_sdk.base import PluginManifest
from autobot_shared.plugin_sdk.plugin_manager import PluginManager

_SCHEMA = {"type": "object", "properties": {"endpoint": {"type": "string"}}, "required": ["endpoint"]}


def _manifest(name: str, schema: dict | None = None):
    return PluginManifest(
        name=name,
        version="1.0.0",
        display_name=name,
        description="boot config test",
        author="test",
        entry_point="x",
        config_schema=schema or {},
    )


def _booted(monkeypatch, provider, manifest):
    """A manager whose loader records the config each plugin is loaded with."""
    manager = PluginManager([], config_provider=provider)
    seen = {}

    async def load_plugin(m, config=None):
        seen[m.name] = config
        return types.SimpleNamespace(name=m.name)

    async def enable(plugin):
        return None

    monkeypatch.setattr(manager._loader, "discover_plugins", lambda: [manifest])
    monkeypatch.setattr(manager._loader, "load_plugin", load_plugin)
    monkeypatch.setattr(pm_module, "enable_attributed", enable)
    return manager, seen


@pytest.mark.asyncio
async def test_a_stored_config_reaches_the_plugin_at_boot(monkeypatch):
    async def provider(name):
        return {"endpoint": "example"}

    manager, seen = _booted(monkeypatch, provider, _manifest("boot-cfg-ok", _SCHEMA))
    await manager.startup()
    assert seen == {"boot-cfg-ok": {"endpoint": "example"}}
    assert manager.get_load_report()["loaded"] == 1


@pytest.mark.asyncio
async def test_a_failing_config_provider_still_leaves_the_plugin_loaded(monkeypatch, caplog):
    async def provider(name):
        raise ConnectionError("redis down")

    manager, seen = _booted(monkeypatch, provider, _manifest("boot-cfg-down"))
    with caplog.at_level("WARNING", logger=pm_module.logger.name):
        await manager.startup()
    assert seen == {"boot-cfg-down": None}
    assert manager.get_load_report()["loaded"] == 1 and manager.get_load_report()["failed"] == []
    assert "ConnectionError" in caplog.text


@pytest.mark.asyncio
async def test_a_slow_config_provider_times_out_and_the_plugin_still_loads(monkeypatch):
    async def provider(name):
        await asyncio.sleep(30)

    monkeypatch.setattr(pm_module, "CONFIG_LOOKUP_TIMEOUT_S", 0.05)
    manager, seen = _booted(monkeypatch, provider, _manifest("boot-cfg-slow"))
    await manager.startup()
    assert seen == {"boot-cfg-slow": None}
    assert manager.get_load_report()["loaded"] == 1


@pytest.mark.asyncio
async def test_a_stored_config_the_schema_now_rejects_loads_with_defaults(monkeypatch, caplog):
    async def provider(name):
        return {"endpoint": 5}  # saved before a schema change: the schema now requires a string

    manager, seen = _booted(monkeypatch, provider, _manifest("boot-cfg-stale", _SCHEMA))
    with caplog.at_level("WARNING", logger=pm_module.logger.name):
        await manager.startup()
    assert seen == {"boot-cfg-stale": None}
    assert manager.get_load_report()["loaded"] == 1
    assert "boot-cfg-stale" in caplog.text and "loading with defaults" in caplog.text
