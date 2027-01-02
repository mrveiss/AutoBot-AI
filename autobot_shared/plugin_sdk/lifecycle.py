# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Host-side reversal of what a plugin registered (#19302).

The host removes a plugin's hooks, tools and capability grants itself on
unload, so cleanup never depends on the plugin's own ``shutdown()``. Tools are
attributed to the plugin that registered them by ``registering_for_plugin``.
"""

import logging
from typing import Any, Callable

from autobot_shared.plugin_attribution import registering_for_plugin, reverse_recorded
from autobot_shared.tool_sdk.registry import get_tool_registry

from .base import BasePlugin, PluginRegistry
from .capabilities import CapabilityChecker
from .hooks import HookRegistry

logger = logging.getLogger(__name__)


#: ``{plugin: what it could not clean up}`` in this process, for the load report (#18023).
_cleanup_failures: dict[str, str] = {}


def report_cleanup_failure(plugin_name: str, action: str, error: Exception) -> None:
    """Record and log that *plugin_name* could not *action*; the report names the error's type, never its text."""
    _cleanup_failures[plugin_name] = f"could not {action}: {type(error).__name__}"
    logger.error("Plugin %s could not %s", plugin_name, action, exc_info=error)


def cleanup_failures() -> dict[str, str]:
    return dict(_cleanup_failures)


def reverse_registrations(plugin_name: str) -> None:
    """Remove every hook, tool, capability grant and provider recorded against *plugin_name*."""
    for error in reverse_recorded(plugin_name):
        report_cleanup_failure(plugin_name, "remove what it registered", error)
    HookRegistry().unregister_plugin(plugin_name)
    get_tool_registry().unregister_plugin(plugin_name)
    CapabilityChecker().revoke_capabilities(plugin_name)


def rollback_failed_load(
    plugins: "PluginRegistry", unified: Callable[[], Any], name: str, registered: bool, manifest_registered: bool
) -> None:
    """Leave nothing half-registered after a failed load; never raises (#19302).

    Skipped when a live plugin of that name exists that this attempt did not register. The unified manifest
    registry is touched only when this attempt registered the manifest.
    """
    if not (registered or not plugins.get_plugin(name)):
        return
    try:
        reverse_registrations(name)  # what a raising initialize() registered
    except Exception:  # noqa: BLE001 -- the registries below must still be cleared
        logger.error("Could not reverse the registrations of failed plugin %s", name, exc_info=True)
    if registered:
        plugins.unregister(name)
    if manifest_registered:
        try:
            unified().unregister(name)
        except Exception:  # noqa: BLE001 -- a failing cleanup must not turn a failed load into a raise
            logger.error("Could not remove manifest %s from the unified registry", name, exc_info=True)


async def initialize_attributed(plugin: BasePlugin) -> None:
    """Run ``plugin.initialize()`` with its tool registrations attributed to the plugin (#19302)."""
    with registering_for_plugin(plugin.manifest.name):
        await plugin.initialize()
    _cleanup_failures.pop(plugin.manifest.name, None)  # it loaded again: what an earlier unload left is old news


async def enable_attributed(plugin: BasePlugin) -> None:
    """Run ``plugin.enable()`` with the tools it registers attributed to the plugin (#19302)."""
    with registering_for_plugin(plugin.manifest.name):
        await plugin.enable()


class RestartRequired(RuntimeError):
    """Changed plugin code takes effect only in a fresh process (#22946).

    A module is never executed twice in one process: ``sys.modules`` surgery and ``importlib.reload`` reach
    one worker, leave the others on the old code and re-run the plugin's import-time effects. The host
    that owns the process decides how to restart it.
    """

    def __init__(self, plugin_name: str) -> None:
        super().__init__(f"Plugin {plugin_name} runs new code only after a restart")
        self.plugin_name = plugin_name
