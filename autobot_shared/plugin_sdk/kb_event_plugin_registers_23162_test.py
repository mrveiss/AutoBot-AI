# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""kb-event-plugin's real callbacks register under the declared hook signatures (#23162).

``on_kb_search`` was declared ``{query, results}`` while the dispatcher sends ``session_id, query,
context_length``; ``_require_declared_params`` (#20888) then refused ``_on_kb_search`` and the plugin
failed to load on a host. This registers the plugin's own bound methods against the real registry.
"""

import importlib.util
from pathlib import Path

from plugin_sdk.hooks import Hook, HookRegistry

_MAIN = Path(__file__).resolve().parents[2] / "plugins" / "core-plugins" / "kb-event-plugin" / "main.py"


def _plugin_without_init():
    spec = importlib.util.spec_from_file_location("kb_event_plugin_main_23162", _MAIN)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.KbEventPlugin.__new__(module.KbEventPlugin)


def test_every_kb_event_plugin_callback_registers_under_its_declared_hook() -> None:
    plugin, hr = _plugin_without_init(), HookRegistry()
    hr.clear()
    pairs = [
        (Hook.ON_MESSAGE_RECEIVED.value, plugin._on_message_received),
        (Hook.ON_KB_SEARCH.value, plugin._on_kb_search),
        (Hook.ON_AGENT_COMPLETE.value, plugin._on_agent_complete),
    ]
    try:
        for hook, callback in pairs:
            hr.register_hook(hook, callback, plugin_name="kb-event-plugin")
        assert all(hr.get_hook_count(hook) == 1 for hook, _ in pairs)
    finally:
        hr.clear()
