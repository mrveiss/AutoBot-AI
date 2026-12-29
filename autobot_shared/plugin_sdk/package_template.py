# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The files of a new package (#24017). The guides in ``docs/developer/PLUGIN_SDK.md`` show these files."""

from __future__ import annotations

import json

from .base import BASE_CONTRACT_VERSION, PluginManifest

_INIT = '"""The {name} package."""\n'

_MAIN = '''"""{name}: counts the tool calls it sees. Replace this with what your package does."""

from autobot_shared.plugin_sdk.base import BasePlugin
from autobot_shared.plugin_sdk.hooks import Hook, HookRegistry


class {class_name}(BasePlugin):
    """The package's one entry class."""

    calls = 0

    async def initialize(self) -> None:
        HookRegistry().register_hook(Hook.ON_TOOL_CALL.value, self.on_tool_call, plugin_name=self.manifest.name)

    async def on_tool_call(self, tool_name: str, args: dict, session_id: str) -> None:
        self.calls += 1

    async def shutdown(self) -> None:
        HookRegistry().unregister_plugin(self.manifest.name)
'''

_TEST = '''"""The package loads, meets its contracts, can be disabled, and does what it says."""

import asyncio
from pathlib import Path

from autobot_shared.plugin_sdk.hooks import Hook, HookRegistry
from autobot_shared.plugin_sdk.package_check import check_package, enabled_package

PACKAGE = Path(__file__).resolve().parent


def test_the_package_meets_its_contracts() -> None:
    assert asyncio.run(check_package(PACKAGE)) == []


def test_a_tool_call_is_counted() -> None:
    async def one_tool_call() -> int:
        async with enabled_package(PACKAGE) as plugin:
            await HookRegistry().call_hook(Hook.ON_TOOL_CALL.value, tool_name="probe", args={}, session_id="s")
            return plugin.calls

    assert asyncio.run(one_tool_call()) == 1
'''


def manifest_data(level: str, name: str, extends: str, author: str) -> dict[str, object]:
    """The ``plugin.json`` of a new package, checked against the manifest's own rules; raises ``ValueError``."""
    data: dict[str, object] = {
        "name": name,
        "version": "0.1.0",
        "display_name": name.replace("_", " ").title(),
        "description": f"A new {level}.",
        "author": author,
        "level": level,
        "extends": extends,
        "base_version": BASE_CONTRACT_VERSION,
        "capabilities": ["agent:read"],  # what receiving on_tool_call needs
        "entry_point": f"{name}.main",
    }
    PluginManifest.model_validate(data)
    return data


def package_files(manifest: dict[str, object]) -> dict[str, str]:
    """``{file name: content}`` for a package with this *manifest*."""
    name = str(manifest["name"])
    # The suffix keeps the class apart from the names main.py imports ("hook" would shadow Hook).
    class_name = "".join(part.capitalize() for part in name.split("_")) + "Package"
    return {
        "__init__.py": _INIT.format(name=name),
        "plugin.json": json.dumps(manifest, indent=2) + "\n",
        "main.py": _MAIN.format(name=name, class_name=class_name),
        f"{name}_test.py": _TEST,
    }
