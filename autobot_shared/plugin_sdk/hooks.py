# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Plugin Hooks System

Event-based extensibility system allowing plugins to register callbacks
for system events.

Issue #730 - Plugin SDK for extensible tool architecture.
Issue #6970 - Hook registry with signatures and validation.
"""

from __future__ import annotations

import inspect
import logging
import threading
import warnings
from enum import Enum
from typing import Any, Awaitable, Callable, Dict, List

from autobot_shared.plugin_attribution import resolve_owner, scope_for

from .base import PluginRegistry, PluginStatus
from .capabilities import CapabilityChecker, PluginCapability

logger = logging.getLogger(__name__)


class Hook(str, Enum):
    """Pre-defined system hooks."""

    # System lifecycle hooks
    ON_STARTUP = "on_startup"
    ON_SHUTDOWN = "on_shutdown"
    ON_CONFIG_CHANGE = "on_config_change"  # not fired: nothing calls it

    # Agent execution hooks
    ON_AGENT_EXECUTE = "on_agent_execute"
    ON_AGENT_COMPLETE = "on_agent_complete"
    ON_AGENT_ERROR = "on_agent_error"

    # Tool execution hooks
    ON_TOOL_CALL = "on_tool_call"
    ON_TOOL_COMPLETE = "on_tool_complete"
    ON_TOOL_ERROR = "on_tool_error"  # not fired: nothing calls it

    # Chat hooks
    ON_MESSAGE_RECEIVED = "on_message_received"
    ON_MESSAGE_SENT = "on_message_sent"  # not fired: nothing calls it

    # Knowledge base hooks (Issue #3278)
    ON_KB_SEARCH = "on_kb_search"
    ON_KB_DOCUMENT_ADDED = "on_kb_document_added"  # not fired: nothing calls it
    ON_KB_DOCUMENT_REMOVED = "on_kb_document_removed"  # not fired: nothing calls it

    # Workflow hooks (Issue #3278)
    ON_WORKFLOW_START = "on_workflow_start"  # not fired: nothing calls it
    ON_WORKFLOW_COMPLETE = "on_workflow_complete"  # not fired: nothing calls it
    ON_WORKFLOW_ERROR = "on_workflow_error"  # not fired: nothing calls it

    # Custom hooks (plugins can define their own)
    CUSTOM = "custom"


class HookSignature:
    """Describes the expected keyword arguments for a hook."""

    def __init__(self, description: str, params: Dict[str, str]) -> None:
        self.description = description
        # Maps param name → type description string
        self.params = params

    def __repr__(self) -> str:
        return f"HookSignature({self.description!r}, params={list(self.params)})"


def _require_declared_params(hook_name: str, callback: Callable, plugin_name: str | None) -> None:
    """Refuse a subscriber that requires a parameter the hook's declared signature does not carry (#20888).

    Such a callback raises ``TypeError`` on every call and the registry only logs it; failing here names the
    plugin and hook at registration instead. Hooks with no declaration (custom ones) are not checked.
    """
    declared = HOOK_REGISTRY.get(hook_name)
    if declared is None:
        return
    try:
        parameters = inspect.signature(callback).parameters.values()
    except (TypeError, ValueError):  # a builtin or C callable has no inspectable signature
        return
    kinds = (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
    missing = [p.name for p in parameters if p.kind in kinds and p.default is p.empty and p.name not in declared.params]
    if missing:
        raise TypeError(
            f"Plugin '{plugin_name or 'unknown'}' hook '{hook_name}': callback requires {missing}, "
            f"which the declared signature does not pass ({list(declared.params)})"
        )


# Registry mapping canonical hook names to their expected signatures.
# Plugins declare hooks by name in PluginManifest.hooks; the loader
# validates each name against this registry and emits a DeprecationWarning
# for any name not found here.
HOOK_REGISTRY: Dict[str, HookSignature] = {
    Hook.ON_STARTUP.value: HookSignature(
        "Called once after all plugins are loaded.",
        {},
    ),
    Hook.ON_SHUTDOWN.value: HookSignature(
        "Called before the application shuts down.",
        {},
    ),
    Hook.ON_CONFIG_CHANGE.value: HookSignature(
        "Called when application configuration changes.",
        {"key": "str", "old_value": "Any", "new_value": "Any"},
    ),
    Hook.ON_AGENT_EXECUTE.value: HookSignature(
        "Called before an agent task is executed.",
        {"agent_name": "str", "session_id": "str", "iteration": "int"},
    ),
    Hook.ON_AGENT_COMPLETE.value: HookSignature(
        "Called after an agent task completes.",
        {"session_id": "str", "iteration": "int", "response": "str"},
    ),
    Hook.ON_AGENT_ERROR.value: HookSignature(
        "Called when an agent task raises an error.",
        {"session_id": "str", "iteration": "int", "error": "str"},
    ),
    Hook.ON_TOOL_CALL.value: HookSignature(
        "Called before each tool is invoked (once per call).",
        {"tool_name": "str", "args": "dict", "session_id": "str"},
    ),
    Hook.ON_TOOL_COMPLETE.value: HookSignature(
        "Called after a turn's tool calls have run, with the turn's execution history (#23162).",
        {"session_id": "str", "execution_history": "list"},
    ),
    Hook.ON_TOOL_ERROR.value: HookSignature(
        "Called when a tool raises an error.",
        {"tool_name": "str", "args": "dict", "error": "Exception"},
    ),
    Hook.ON_MESSAGE_RECEIVED.value: HookSignature(
        "Called when a chat message is received.",
        {"session_id": "str", "message": "str"},
    ),
    Hook.ON_MESSAGE_SENT.value: HookSignature(
        "Called when a chat message is sent.",
        {"session_id": "str", "message": "str"},
    ),
    Hook.ON_KB_SEARCH.value: HookSignature(
        "Called after an agentic knowledge-base search, with the retrieved context's length (#23162).",
        {"session_id": "str", "query": "str", "context_length": "int"},
    ),
    Hook.ON_KB_DOCUMENT_ADDED.value: HookSignature(
        "Called when a document is added to the knowledge base.",
        {"document_id": "str", "metadata": "dict"},
    ),
    Hook.ON_KB_DOCUMENT_REMOVED.value: HookSignature(
        "Called when a document is removed from the knowledge base.",
        {"document_id": "str"},
    ),
    Hook.ON_WORKFLOW_START.value: HookSignature(
        "Called when a workflow begins execution.",
        {"workflow_id": "str", "context": "dict"},
    ),
    Hook.ON_WORKFLOW_COMPLETE.value: HookSignature(
        "Called when a workflow finishes successfully.",
        {"workflow_id": "str", "result": "Any"},
    ),
    Hook.ON_WORKFLOW_ERROR.value: HookSignature(
        "Called when a workflow raises an error.",
        {"workflow_id": "str", "error": "Exception"},
    ),
    Hook.CUSTOM.value: HookSignature(
        "Generic custom hook for plugin-defined events.",
        {},
    ),
}


#: What a package needs to receive a hook, by what the hook carries (#17459); None carries nothing of ours.
HOOK_CAPABILITIES: Dict[str, PluginCapability | None] = {
    Hook.ON_STARTUP.value: None,
    Hook.ON_SHUTDOWN.value: None,
    Hook.CUSTOM.value: None,  # the caller of a custom hook chooses what it passes
    Hook.ON_CONFIG_CHANGE.value: PluginCapability.SYSTEM_ENV,
    Hook.ON_AGENT_EXECUTE.value: PluginCapability.AGENT_READ,
    Hook.ON_AGENT_COMPLETE.value: PluginCapability.AGENT_READ,
    Hook.ON_AGENT_ERROR.value: PluginCapability.AGENT_READ,
    Hook.ON_TOOL_CALL.value: PluginCapability.AGENT_READ,
    Hook.ON_TOOL_COMPLETE.value: PluginCapability.AGENT_READ,
    Hook.ON_TOOL_ERROR.value: PluginCapability.AGENT_READ,
    Hook.ON_MESSAGE_RECEIVED.value: PluginCapability.AGENT_READ,
    Hook.ON_MESSAGE_SENT.value: PluginCapability.AGENT_READ,
    Hook.ON_KB_SEARCH.value: PluginCapability.KB_READ,
    Hook.ON_KB_DOCUMENT_ADDED.value: PluginCapability.KB_READ,
    Hook.ON_KB_DOCUMENT_REMOVED.value: PluginCapability.KB_READ,
    Hook.ON_WORKFLOW_START.value: PluginCapability.WORKFLOW_READ,
    Hook.ON_WORKFLOW_COMPLETE.value: PluginCapability.WORKFLOW_READ,
    Hook.ON_WORKFLOW_ERROR.value: PluginCapability.WORKFLOW_READ,
}


def _may_receive(plugin_name: str | None, hook_name: str) -> bool:
    """A package receives a hook only when granted what the hook carries; the refusal is recorded."""
    needed = HOOK_CAPABILITIES.get(hook_name)
    if plugin_name is None or needed is None:
        return True
    return CapabilityChecker().permits(plugin_name, needed, f"hook {hook_name}")


def validate_hook_names(hook_names: List[str], plugin_name: str = "unknown") -> None:
    """Emit a DeprecationWarning for any hook name not in HOOK_REGISTRY.

    Args:
        hook_names: Hook names declared in a plugin manifest.
        plugin_name: Plugin identifier, used in the warning message.
    """
    for name in hook_names:
        if name not in HOOK_REGISTRY:
            warnings.warn(
                f"Plugin '{plugin_name}' declares unknown hook '{name}'. "
                "This hook is not in HOOK_REGISTRY and may not be called. "
                "Use a name from plugin_sdk.hooks.Hook or register a custom "
                "hook in HOOK_REGISTRY before declaring it.",
                DeprecationWarning,
                stacklevel=2,
            )
            logger.warning(
                "Plugin '%s' declares unknown hook '%s' — not in HOOK_REGISTRY",
                plugin_name,
                name,
            )


def is_plugin_active(plugin_name: str | None) -> bool:
    """False when the owning plugin is known and not ENABLED (#19302).

    Only an enabled plugin's callbacks and tools run. A name the registry does not know
    is a host callback and is not gated. The loader registers a plugin (not ENABLED) before it
    initialises, so a plugin still initialising is gated until the host records ENABLED.
    """
    plugin = PluginRegistry().get_plugin(plugin_name) if plugin_name else None
    return plugin is None or plugin.status == PluginStatus.ENABLED


def is_package_running(plugin_name: str) -> bool:
    """For an entry recorded as a package's: whether that package is loaded and ENABLED (#23844).

    Unlike :func:`is_plugin_active`, a name the plugin registry does not know is no: an entry that outlived its
    package, because removing it failed, must not look active.
    """
    plugin = PluginRegistry().get_plugin(plugin_name)
    return plugin is not None and plugin.status == PluginStatus.ENABLED


ActivityRefresher = Callable[[], Awaitable[None]]
_activity_refresher: ActivityRefresher | None = None


def set_activity_refresher(refresher: ActivityRefresher | None) -> None:
    """Let the host reconcile plugin status with its durable record before each dispatch (#21944)."""
    global _activity_refresher
    _activity_refresher = refresher


async def refresh_plugin_activity() -> None:
    """Run the host's refreshers: approvals, then statuses; a failing one keeps what is held (fail static)."""
    await CapabilityChecker().refresh_all()
    if _activity_refresher is None:
        return
    try:
        await _activity_refresher()
    except Exception as exc:  # noqa: BLE001 -- keeps current statuses (fail static); dispatch never fails on a read
        logger.warning("Plugin activity refresh failed, keeping current statuses: %s", exc)


class HookRegistry:
    """
    Singleton registry for managing hooks and callbacks.

    Allows plugins to register callbacks for system events.
    """

    _instance: "HookRegistry" | None = None
    _instance_lock = threading.Lock()
    _hooks: Dict[str, List[Any]] = {}  # Each entry is a dict with callback and plugin_name keys

    def __new__(cls):
        """Singleton pattern (double-checked locking, #11637)."""
        if cls._instance is None:
            with cls._instance_lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
        return cls._instance

    def register_hook(
        self,
        hook_name: str,
        callback: Callable,
        plugin_name: str | None = None,
    ) -> None:
        """
        Register a callback for a hook.

        A callback on a hook marked "not fired" on :class:`Hook` never runs.

        Args:
            hook_name: Hook name (use Hook enum values)
            callback: Async or sync callable
            plugin_name: Plugin name for tracking (optional)
        """
        _require_declared_params(hook_name, callback, plugin_name)
        plugin_name = resolve_owner(plugin_name)  # inside plugin context: the plugin itself, never another (#19302)
        if hook_name not in self._hooks:
            self._hooks[hook_name] = []

        # #19302: a repeat registration of the same callback fires once, not twice
        if any(cb["callback"] == callback and cb["plugin_name"] == plugin_name for cb in self._hooks[hook_name]):
            return

        # Store callback with metadata
        callback_info = {
            "callback": callback,
            "plugin_name": plugin_name,
        }
        self._hooks[hook_name].append(callback_info)

        logger.info(
            "Registered hook '%s' for plugin '%s'",
            hook_name,
            plugin_name or "unknown",
        )

    def unregister_hook(self, hook_name: str, plugin_name: str | None = None) -> None:
        """
        Unregister callbacks for a hook.

        Args:
            hook_name: Hook name
            plugin_name: If provided, only unregister callbacks from this plugin
        """
        if hook_name not in self._hooks:
            return

        if plugin_name:
            # Remove only callbacks from specified plugin
            self._hooks[hook_name] = [cb for cb in self._hooks[hook_name] if cb["plugin_name"] != plugin_name]
            logger.info("Unregistered hook '%s' for plugin '%s'", hook_name, plugin_name)
        else:
            # Remove all callbacks
            del self._hooks[hook_name]
            logger.info("Unregistered all callbacks for hook '%s'", hook_name)

    def unregister_plugin(self, plugin_name: str) -> int:
        """Remove every callback *plugin_name* registered, on any hook (#19302).

        The host calls this on unload so cleanup never depends on the plugin's
        own ``shutdown()``. Returns the number of callbacks removed.
        """
        removed = 0
        for hook_name in list(self._hooks):
            kept = [cb for cb in self._hooks[hook_name] if cb["plugin_name"] != plugin_name]
            removed += len(self._hooks[hook_name]) - len(kept)
            if kept:
                self._hooks[hook_name] = kept
            else:
                del self._hooks[hook_name]
        if removed:
            logger.info("Unregistered %d hook callback(s) for plugin '%s'", removed, plugin_name)
        return removed

    async def call_hook(
        self,
        hook_name: str,
        *args,
        **kwargs,
    ) -> List[Any]:
        """
        Call all callbacks registered for a hook.

        Args:
            hook_name: Hook name
            *args: Positional arguments to pass to callbacks
            **kwargs: Keyword arguments to pass to callbacks

        Returns:
            List of results from all callbacks
        """
        if hook_name not in self._hooks:
            return []
        await refresh_plugin_activity()
        results = []
        for callback_info in self._hooks[hook_name]:
            callback = callback_info["callback"]
            plugin_name = callback_info["plugin_name"]
            if not is_plugin_active(plugin_name) or not _may_receive(plugin_name, hook_name):
                continue

            try:
                # Handle both async and sync callbacks; a tool it registers is attributed to its plugin (#19302)
                with scope_for(plugin_name):
                    if inspect.iscoroutinefunction(callback):
                        result = await callback(*args, **kwargs)
                    else:
                        result = callback(*args, **kwargs)

                results.append(result)

            except Exception as e:
                logger.error(
                    "Error calling hook '%s' for plugin '%s': %s",
                    hook_name,
                    plugin_name or "unknown",
                    e,
                    exc_info=True,
                )

        logger.debug("Called hook '%s' with %d callbacks", hook_name, len(results))
        return results

    def subscriptions(self, plugin_name: str) -> List[tuple[str, Callable]]:
        """``(hook name, callback)`` for everything *plugin_name* registered (#24017)."""
        return [
            (hook, entry["callback"])
            for hook, entries in self._hooks.items()
            for entry in entries
            if entry["plugin_name"] == plugin_name
        ]

    def get_hook_count(self, hook_name: str) -> int:
        """Get number of callbacks registered for a hook."""
        return len(self._hooks.get(hook_name, []))

    def get_all_hooks(self) -> Dict[str, int]:
        """Get all registered hooks with callback counts."""
        return {hook: len(callbacks) for hook, callbacks in self._hooks.items()}

    def clear(self) -> None:
        """Clear all registered hooks."""
        self._hooks.clear()
        logger.info("Cleared hook registry")
