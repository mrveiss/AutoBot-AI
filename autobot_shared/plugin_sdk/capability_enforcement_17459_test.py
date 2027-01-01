# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A declared capability is checked where the base hands something out, and recorded (#17459)."""

import asyncio
import json
import sys

import pytest

from autobot_shared.http_client_manager import HTTPClientManager
from autobot_shared.plugin_attribution import registering_for_plugin
from autobot_shared.plugin_sdk import capability_use
from autobot_shared.plugin_sdk.base import PluginManifest, PluginRegistry
from autobot_shared.plugin_sdk.capabilities import (
    CapabilityChecker,
    CapabilityError,
    PluginCapability,
    set_grant_source,
)
from autobot_shared.plugin_sdk.credential_binding import CredentialUnavailableError
from autobot_shared.plugin_sdk.hooks import HOOK_CAPABILITIES, HOOK_REGISTRY, Hook, HookRegistry
from autobot_shared.plugin_sdk.loader import PluginLoader
from autobot_shared.plugin_sdk.package_grants import gated_resolver
from autobot_shared.security import ssrf_guard
from autobot_shared.tool_sdk.registry import get_tool_registry

_MODULE = """
from autobot_shared.plugin_sdk.base import BasePlugin
from autobot_shared.plugin_sdk.capabilities import CapabilityChecker, PluginCapability
from autobot_shared.plugin_sdk.hooks import Hook, HookRegistry
from autobot_shared.tool_sdk.base import BaseTool, ToolMetadata, ToolPermission, ToolResult
from autobot_shared.tool_sdk.registry import get_tool_registry


class Tool_{name}(BaseTool):
    metadata = ToolMetadata(name="{name}_tool", description="fx", permission=ToolPermission.PUBLIC)
    input_schema = {{"type": "object", "properties": {{}}, "required": []}}

    async def execute(self, validated_input):
        return ToolResult(success=True, data="ran")


class Plugin_{name}(BasePlugin):
    seen = 0

    async def initialize(self):
        self.at_start = list(CapabilityChecker().get_granted_capabilities(self.manifest.name))
        HookRegistry().register_hook(Hook.ON_MESSAGE_RECEIVED.value, self.on_message, self.manifest.name)
        get_tool_registry().register(Tool_{name})

    async def on_message(self, session_id, message):
        self.seen += 1

    async def shutdown(self):
        pass
"""


class _Redis:
    def __init__(self) -> None:
        self.written: list[dict] = []

    async def xadd(self, stream, entry, maxlen=None) -> None:
        self.written.append(entry)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    redis = _Redis()

    async def client(database="main"):
        return redis

    monkeypatch.setattr(capability_use, "get_async_redis_client", client)
    CapabilityChecker().clear()
    before = set(sys.modules)
    yield redis
    for name in list(PluginRegistry().get_all_plugins()):
        if name.startswith("cap_"):
            HookRegistry().unregister_plugin(name)
            get_tool_registry().unregister_plugin(name)
            PluginRegistry().unregister(name)
    for name in set(sys.modules) - before:
        if name.startswith("cap_"):
            del sys.modules[name]
    set_grant_source(None)
    CapabilityChecker().clear()


def _approved(record: dict[str, list[str]]) -> None:
    async def source(name: str, declared: list[str]) -> list[str]:
        return record.get(name, [])

    set_grant_source(source)


def _write_package(root, name, declared, module):
    package = root / name
    package.mkdir(exist_ok=True)
    manifest = dict(
        name=name, version="1.0.0", display_name=name, description=name, author="a", entry_point=f"{name}.main"
    )
    (package / "plugin.json").write_text(json.dumps({**manifest, "capabilities": declared}), encoding="utf-8")
    (package / "main.py").write_text(module.format(name=name), encoding="utf-8")
    return package


async def _load(root, name, declared, *, trusted=False, module=_MODULE):
    """A real package on disk, loaded and enabled."""
    package = _write_package(root, name, declared, module)
    loader = PluginLoader([package], trusted_roots=[root] if trusted else [])
    plugin = await loader.load_plugin(loader.discover_plugins()[0])
    if plugin is not None:
        await plugin.enable()
    return loader, plugin


async def _message() -> None:
    await HookRegistry().call_hook(Hook.ON_MESSAGE_RECEIVED.value, session_id="s", message="hello")


def test_every_hook_says_what_it_needs() -> None:
    assert set(HOOK_CAPABILITIES) == set(HOOK_REGISTRY)


def test_a_hook_is_refused_for_that_package_only_and_the_base_goes_on(tmp_path, caplog) -> None:
    async def scenario():
        _, ungranted = await _load(tmp_path, "cap_without", [])
        _, granted = await _load(tmp_path, "cap_with", ["agent:read"], trusted=True)
        base_ran = []
        HookRegistry().register_hook(Hook.ON_MESSAGE_RECEIVED.value, lambda session_id, message: base_ran.append(1))
        with caplog.at_level("WARNING"):
            await _message()
        return ungranted.seen, granted.seen, len(base_ran)

    assert asyncio.run(scenario()) == (0, 1, 1)
    assert "Package cap_without was refused agent:read" in caplog.text


def test_uses_are_audited_with_a_count_and_not_one_entry_per_call(tmp_path, _clean) -> None:
    async def scenario():
        await _load(tmp_path, "cap_busy", ["agent:read"], trusted=True)
        for _call in range(50):
            await _message()
        await asyncio.sleep(0)
        await CapabilityChecker().flush_audit()

    asyncio.run(scenario())

    mine = [e for e in _clean.written if e["operation"] == "hook on_message_received"]
    assert [e["granted"] for e in mine] == ["True"] * len(mine) and len(mine) <= 2
    assert sum(int(e["metadata"].split(": ")[1].rstrip("}")) for e in mine) == 50


def test_a_refusal_is_in_the_audit_trail(tmp_path, _clean) -> None:
    async def scenario():
        await _load(tmp_path, "cap_refused", [])
        await _message()
        await CapabilityChecker().flush_audit()

    asyncio.run(scenario())

    assert ("cap_refused", "False") in {(e["plugin_name"], e["granted"]) for e in _clean.written}


def test_an_approval_holds_after_a_restart_and_an_update_that_needs_more_waits(tmp_path) -> None:
    _approved({"cap_kept": ["agent:read"]})

    async def scenario():
        loader, first = await _load(tmp_path, "cap_kept", ["agent:read"])
        await loader.unload_plugin("cap_kept")
        CapabilityChecker().clear()  # a new process holds nothing in memory
        _, again = await _load(tmp_path, "cap_kept", ["agent:read", "agent:execute"])
        return first.at_start, again.at_start

    first, again = asyncio.run(scenario())

    assert first == again == [PluginCapability.AGENT_READ]  # in place before initialize(), and no more


def test_an_unloaded_package_s_grant_is_not_its_replacement_s(tmp_path) -> None:
    async def scenario():
        loader, _ = await _load(tmp_path, "cap_same", ["network:outbound"], trusted=True)
        await loader.unload_plugin("cap_same")
        with pytest.raises(CapabilityError):  # nothing is granted between the two
            CapabilityChecker().require("cap_same", "network:outbound", "send")
        await _load(tmp_path, "cap_same", ["network:outbound"])
        with pytest.raises(CapabilityError):
            await CapabilityChecker().check("cap_same", PluginCapability.NETWORK_OUTBOUND)

    asyncio.run(scenario())


def test_a_load_that_fails_leaves_no_grant(tmp_path) -> None:
    async def scenario():
        return await _load(tmp_path, "cap_broken", ["agent:read"], trusted=True, module="raise RuntimeError('no')\n")

    _, plugin = asyncio.run(scenario())

    assert plugin is None
    assert CapabilityChecker().get_granted_capabilities("cap_broken") == []


def test_a_tool_runs_only_with_agent_execute(tmp_path) -> None:
    async def scenario():
        await _load(tmp_path, "cap_idle", [])
        await _load(tmp_path, "cap_runs", ["agent:execute"], trusted=True)
        registry = get_tool_registry()
        return await registry.execute("cap_idle_tool", {}), await registry.execute("cap_runs_tool", {})

    refused, ran = asyncio.run(scenario())

    assert not refused.success and "agent:execute" in refused.error
    assert ran.success and ran.data == "ran"


def test_outbound_http_is_refused_before_anything_is_sent(tmp_path) -> None:
    async def scenario():
        await _load(tmp_path, "cap_offline", [])
        with registering_for_plugin("cap_offline"):
            await HTTPClientManager().request("GET", "https://example.invalid/")

    with pytest.raises(CapabilityError):
        asyncio.run(scenario())


def test_the_guarded_fetch_needs_network_outbound_of_a_package_and_nothing_of_the_base(tmp_path, monkeypatch) -> None:
    async def internal(url) -> bool:
        return True

    monkeypatch.setattr(ssrf_guard, "_is_trusted_internal", internal)

    async def scenario():
        await _load(tmp_path, "cap_nofetch", [])
        with registering_for_plugin("cap_nofetch"):
            with pytest.raises(CapabilityError):
                await ssrf_guard.fetch_safe_url("https://example.invalid/")
            with pytest.raises(CapabilityError):  # a hop to an internal origin resolves no host
                await ssrf_guard._open_hop_session("https://example.invalid/", None, None, True)
        with pytest.raises(ssrf_guard.SSRFError):  # the base gets as far as the address check
            await ssrf_guard.fetch_safe_url("http://127.0.0.1/")

    asyncio.run(scenario())


def test_two_loads_at_once_build_the_package_once(tmp_path) -> None:
    counting = _MODULE.replace(
        "    seen = 0\n",
        "    seen = 0\n    built = []\n\n    def __init__(self, *args):\n"
        "        super().__init__(*args)\n        self.built.append(1)\n",
    )

    async def slow(name: str, declared: list[str]) -> list[str]:
        await asyncio.sleep(0)
        return declared

    async def scenario():
        set_grant_source(slow)
        loader = PluginLoader([_write_package(tmp_path, "cap_twice", ["agent:read"], counting)])
        manifest = loader.discover_plugins()[0]
        return await asyncio.gather(loader.load_plugin(manifest), loader.load_plugin(manifest))

    loaded = [plugin for plugin in asyncio.run(scenario()) if plugin is not None]

    assert len(loaded) == 1 and loaded[0].built == [1]


def test_the_credential_resolver_answers_only_with_system_env(tmp_path) -> None:
    async def scenario():
        await _load(tmp_path, "cap_nokey", [])
        await _load(tmp_path, "cap_key", ["system:env"], trusted=True)

    asyncio.run(scenario())

    with pytest.raises(CredentialUnavailableError):
        gated_resolver("cap_nokey", str.lower)("A_KEY")
    assert gated_resolver("cap_key", str.lower) is str.lower


def test_an_unknown_capability_is_refused_when_the_manifest_is_read() -> None:
    fields = dict(name="x", version="1.0.0", display_name="x", description="x", author="a", entry_point="x.main")

    with pytest.raises(ValueError, match="capabilities"):
        PluginManifest(**fields, capabilities=["everything:all"])
