# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The shared contract checks, run over a package's own directory, wherever it is (#24017).

``async with enabled_package(directory)`` is for a package's own tests of what it does.

``await check_package(directory)`` loads the package as a plugin directory would, enables it, runs what it
registered through the contracts of :mod:`~autobot_shared.plugin_sdk.point_catalog`, disables it and unloads
it. **Both run the package's code in this process**: use them on a package you wrote or have read.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from autobot_shared.tool_sdk.registry import get_tool_registry

from .base import BasePlugin, PluginManifest, PluginStatus, base_version_refusal
from .hooks import HOOK_CAPABILITIES, HookRegistry
from .lifecycle import enable_attributed
from .loader import PluginLoader
from .manifest_reading import manifest_fault
from .package_order import plugin_form_refusal
from .point_catalog import CHAT_TOOL, CONTRACTS, EVENT_HOOK
from .route_registry import RouteRegistry


async def check_package(directory: Path) -> list[str]:
    """The problems of the package in *directory*; empty when it loads, meets its contracts and can be disabled."""
    before = _tool_names()
    loader, plugin, problems = await _load(directory.resolve())
    if plugin is None:
        return problems
    name = plugin.manifest.name
    try:
        problems = await _enabled_problems(plugin, before) + await _disabled_problems(plugin, before)
    finally:
        unloaded = await loader.unload_plugin(name)
    if not unloaded:
        problems.append("did not unload; the log says why")
    if HookRegistry().subscriptions(name) or _tool_names() - before or RouteRegistry().routes(name):
        problems.append("left hooks, tools or routes registered after unload")
    return problems


@asynccontextmanager
async def enabled_package(directory: Path) -> AsyncIterator[BasePlugin]:
    """The package in *directory*, loaded and enabled for a test of what it does; disabled and unloaded after.

    Raises ``ValueError`` when it does not load.
    """
    loader, plugin, problems = await _load(directory.resolve())
    if plugin is None:
        raise ValueError("; ".join(problems))
    try:
        await enable_attributed(plugin)
        yield plugin
    finally:
        try:
            if plugin.status is PluginStatus.ENABLED:
                await plugin.disable()
        finally:
            await loader.unload_plugin(plugin.manifest.name)


async def _load(directory: Path) -> tuple[PluginLoader, BasePlugin | None, list[str]]:
    """The loaded package, or why there is none."""
    # Its own directory is the trusted root here: it is granted what it declares, and nothing it leaves out.
    loader = PluginLoader(plugin_dirs=[directory], trusted_roots=[directory])
    manifest, problems = _read_manifest(directory)
    if manifest is None or (problems := _form_problems(manifest, directory)):
        return loader, None, problems
    found = next((m for m in loader.discover_plugins() if m.name == manifest.name), None)
    plugin = await loader.load_plugin(found) if found else None
    return loader, plugin, [] if plugin else ["did not load; the log says why"]


def _read_manifest(directory: Path) -> tuple[PluginManifest | None, list[str]]:
    try:
        data = json.loads((directory / "plugin.json").read_text(encoding="utf-8"))
        return PluginManifest.model_validate(data), []
    except (OSError, ValueError) as error:
        return None, [f"plugin.json: {manifest_fault(error)}"]


def _form_problems(manifest: PluginManifest, directory: Path) -> list[str]:
    """What is wrong before any of the package's code may run."""
    if reason := base_version_refusal(manifest.base_version) or plugin_form_refusal(manifest):
        return [reason]
    package = manifest.name.replace("-", "_")
    first, _, module = manifest.entry_point.partition(".")
    # The loader reads <module>.py at the top of the directory, whatever the directory is called.
    if first not in (package, directory.name) or "." in module or not (directory / f"{module}.py").is_file():
        return [f"entry_point must be '{package}.<module>', with <module>.py at the top of the package directory"]
    if _taken_elsewhere(first, directory):
        return [f"another module named '{first}' is installed; rename the package"]
    return []


def _taken_elsewhere(name: str, directory: Path) -> bool:
    """Whether importing the package's name would reach code outside *directory*. Nothing is imported to tell."""
    if not name.isidentifier():  # not importable: the loader reads it by file path
        return False
    if name in sys.modules:
        places = list(getattr(sys.modules[name], "__path__", []))
    elif spec := importlib.util.find_spec(name):
        places = list(spec.submodule_search_locations or [])
    else:
        return False
    return directory not in [Path(place).resolve() for place in places]


def _tool_names() -> set[str]:
    return {tool.name for tool in get_tool_registry().list_tools()}


async def _enabled_problems(plugin: BasePlugin, tools_before: set[str]) -> list[str]:
    """Enable the package and run everything it registered through its point's contract."""
    try:
        await enable_attributed(plugin)
    except Exception as error:  # noqa: BLE001 -- whatever the package raises is the finding
        return [f"enable() raised {type(error).__name__}"]
    if plugin.status is not PluginStatus.ENABLED:
        return ["enable() did not call BasePlugin.enable()"]
    problems = _route_problems(plugin)
    subscriptions = HookRegistry().subscriptions(plugin.manifest.name)
    if not subscriptions and not _tool_names() - tools_before and not plugin.manifest.routes:
        problems.append("registered no hook and no tool, so there is nothing it does")
    for subscription in subscriptions:
        needed = HOOK_CAPABILITIES.get(subscription[0])
        if needed is not None and needed not in plugin.manifest.capabilities:
            problems.append(f"subscribes to {subscription[0]} without declaring {needed.value}")
        if why := CONTRACTS[EVENT_HOOK].check(subscription):
            problems.append(f"{EVENT_HOOK}: {why}")
    for name in sorted(_tool_names() - tools_before):
        if why := CONTRACTS[CHAT_TOOL].check(get_tool_registry().get(name)):
            problems.append(f"{CHAT_TOOL} {name}: {why}")
    return problems


def _route_problems(plugin: BasePlugin) -> list[str]:
    """A declared route with no handler answers 404."""
    filled = {entry.route for entry in RouteRegistry().routes(plugin.manifest.name)}
    return [f"declares {r.method} {r.path} and registers no handler" for r in plugin.manifest.routes if r not in filled]


async def _disabled_problems(plugin: BasePlugin, tools_before: set[str]) -> list[str]:
    try:
        await plugin.disable()
    except Exception as error:  # noqa: BLE001 -- as above
        return [f"disable() raised {type(error).__name__}"]
    if plugin.status is not PluginStatus.DISABLED:
        return ["disable() did not call BasePlugin.disable()"]
    return ["still offers tools when disabled"] if _tool_names() - tools_before else []
