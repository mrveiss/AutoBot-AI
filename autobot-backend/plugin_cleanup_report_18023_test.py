# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A core plugin that cannot unregister its tool logs it and shows it in the load report (#18023)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from autobot_shared.plugin_sdk import PluginLoader, lifecycle
from autobot_shared.plugin_sdk.plugin_manager import PluginManager
from testkit.plugin_modules import plugin_modules_restored

_CORE_PLUGINS = Path(__file__).resolve().parents[1] / "plugins" / "core-plugins"
_plugin_modules = pytest.fixture(plugin_modules_restored, autouse=True)


class _BrokenRegistry:
    def unregister(self, name: str) -> None:
        raise RuntimeError("torn down")


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["image-generation-plugin", "video-generation-plugin"])
async def test_a_failed_unregister_is_logged_and_reported(name, monkeypatch, caplog) -> None:
    monkeypatch.setattr(lifecycle, "_cleanup_failures", {})
    loader = PluginLoader(plugin_dirs=[_CORE_PLUGINS])
    manifest = next(m for m in loader.discover_plugins() if m.name == name)
    plugin = await loader.load_plugin(manifest)
    module = sys.modules[type(plugin).__module__]
    try:
        with monkeypatch.context() as patched:
            patched.setattr(module, "get_tool_registry", _BrokenRegistry)
            await plugin.shutdown()
    finally:
        await loader.unload_plugin(name)

    assert PluginManager().get_load_report()["cleanup_failures"] == {
        name: "could not unregister its tool: RuntimeError"
    }
    assert f"Plugin {name} could not unregister its tool" in caplog.text
