# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Approvals are recorded by the host, forgotten on unload but not on disable, and checked by the base's stores (#17459)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

import plugin_approvals
import plugin_manager
import plugin_refusals
from autobot_shared.egress_allowlist import register_internal_origin_provider
from autobot_shared.file_types_contract import TEXT_CATEGORIES, FileType
from autobot_shared.plugin_attribution import registering_for_plugin
from autobot_shared.plugin_sdk.base import BasePlugin, PluginManifest, PluginRegistry
from autobot_shared.plugin_sdk.capabilities import CapabilityChecker, CapabilityError, PluginCapability
from autobot_shared.plugin_sdk.loader import PluginLoader
from file_type_registry import file_types
from llm_shared.observability import registry as observers

_NAME = "cap-host"
_ADMIN = {"username": "root", "user_id": "u-1"}


class _Redis(dict):
    async def set(self, key, value) -> None:
        self[key] = value

    async def get(self, key):
        return super().get(key)

    async def delete(self, key) -> None:
        self.pop(key, None)


@pytest.fixture
def redis(monkeypatch):
    held = _Redis()

    async def client(database="main"):
        return held

    monkeypatch.setattr(plugin_approvals, "get_async_redis_client", client)
    monkeypatch.setattr(plugin_approvals, "audit_log", AsyncMock(return_value=True))
    CapabilityChecker().clear()
    yield held
    PluginRegistry().unregister(_NAME)
    CapabilityChecker().clear()


def _loaded(monkeypatch) -> None:
    manifest = SimpleNamespace(name=_NAME, capabilities=[PluginCapability.KB_READ])
    plugin = SimpleNamespace(manifest=manifest)
    monkeypatch.setattr(plugin_refusals, "PluginRegistry", lambda: SimpleNamespace(get_plugin=lambda name: plugin))


def _approval(*capabilities: str):
    return plugin_manager.ApproveCapabilitiesRequest(capabilities=list(capabilities))


@pytest.mark.asyncio
async def test_an_approval_is_recorded_and_only_of_what_is_declared(redis, monkeypatch) -> None:
    _loaded(monkeypatch)

    await plugin_manager.approve_plugin_capabilities(_NAME, _approval("kb:read"), admin_check=True, user=_ADMIN)
    with pytest.raises(HTTPException) as refused:
        await plugin_manager.approve_plugin_capabilities(
            _NAME, _approval("system:admin"), admin_check=True, user=_ADMIN
        )

    assert refused.value.status_code == 400
    assert await plugin_approvals.approved_capabilities(_NAME, ["kb:read"]) == ["kb:read"]


@pytest.mark.asyncio
async def test_a_package_that_could_not_load_can_be_approved(redis, monkeypatch) -> None:
    manifest = SimpleNamespace(name=_NAME, capabilities=[PluginCapability.LLM_CALL])
    loader = SimpleNamespace(discover_plugins=lambda: [manifest])
    monkeypatch.setattr(plugin_manager, "get_plugin_loader", lambda: loader)

    await plugin_manager.approve_plugin_capabilities(_NAME, _approval("llm:call"), admin_check=True, user=_ADMIN)

    assert await plugin_approvals.approved_capabilities(_NAME, ["llm:call"]) == ["llm:call"]


def _host(monkeypatch) -> None:
    loader = SimpleNamespace(unload_plugin=AsyncMock(return_value=True))
    monkeypatch.setattr(plugin_manager, "get_plugin_loader", lambda: loader)
    monkeypatch.setattr(plugin_manager, "decide_plugin_enabled", AsyncMock(return_value=(True, True)))


async def _held() -> list[str]:
    return await plugin_approvals.approved_capabilities(_NAME, ["kb:read"])


async def _approve() -> None:
    await plugin_approvals.save_approval(_NAME, ["kb:read"], ["kb:read"], "root")


@pytest.mark.asyncio
async def test_disable_keeps_the_approval_and_unload_forgets_it(redis, monkeypatch) -> None:
    _host(monkeypatch)
    await _approve()

    await plugin_manager.disable_plugin(_NAME, admin_check=True, user=_ADMIN)
    assert await _held() == ["kb:read"]
    await plugin_manager.unload_plugin(_NAME, admin_check=True, user=_ADMIN)

    assert await _held() == []


@pytest.mark.asyncio
async def test_a_changed_declaration_is_granted_nothing_and_the_old_worker_keeps_its_approval(redis) -> None:
    await _approve()

    assert await plugin_approvals.approved_capabilities(_NAME, ["kb:read", "llm:call"]) == []  # the new version
    assert await _held() == ["kb:read"]  # a worker still on the old one


@pytest.mark.asyncio
async def test_an_approval_of_the_new_version_survives_the_old_worker(redis) -> None:
    new = ["kb:read", "llm:call"]
    await plugin_approvals.save_approval(_NAME, new, new, "root")

    assert await _held() == []  # the old worker is granted nothing
    assert await plugin_approvals.approved_capabilities(_NAME, new) == new


@pytest.mark.asyncio
async def test_an_approval_and_its_removal_are_each_audited_with_the_actor(redis) -> None:
    await _approve()
    assert await plugin_approvals.forget_approval(_NAME, "ops") is True

    written = [
        (c.args[0].value, c.kwargs["user_id"], c.kwargs["durable"]) for c in plugin_approvals.audit_log.mock_calls
    ]
    assert written == [("plugin.approve", "root", True), ("plugin.approval_remove", "ops", True)]


@pytest.mark.asyncio
async def test_a_failing_store_does_not_block_unload(redis, monkeypatch) -> None:
    _host(monkeypatch)
    await CapabilityChecker().admit(_NAME, [PluginCapability.KB_READ], trusted=True)
    monkeypatch.setattr(plugin_approvals, "get_async_redis_client", AsyncMock(side_effect=OSError("down")))

    answer = await plugin_manager.unload_plugin(_NAME, admin_check=True, user=_ADMIN)

    assert answer["message"].endswith(plugin_approvals.APPROVAL_REMAINS)
    assert CapabilityChecker().get_granted_capabilities(_NAME) == []


class _FailsToShutDown(BasePlugin):
    async def initialize(self) -> None:
        pass

    async def shutdown(self) -> None:
        raise RuntimeError("no")


@pytest.mark.asyncio
async def test_an_unload_by_a_worker_without_the_package_changes_nothing(redis, monkeypatch) -> None:
    monkeypatch.setattr(plugin_manager, "get_plugin_loader", lambda: PluginLoader([]))
    await _approve()
    await CapabilityChecker().admit(_NAME, [PluginCapability.KB_READ], trusted=True)

    with pytest.raises(HTTPException) as refused:
        await plugin_manager.unload_plugin(_NAME, admin_check=True, user=_ADMIN)

    assert refused.value.status_code == 404
    assert await _held() == ["kb:read"]
    assert CapabilityChecker().get_granted_capabilities(_NAME) == [PluginCapability.KB_READ]
    assert [call.args[0].value for call in plugin_approvals.audit_log.mock_calls] == ["plugin.approve"]


@pytest.mark.asyncio
async def test_a_package_whose_shutdown_fails_is_unloaded_and_loses_its_approval(redis, monkeypatch) -> None:
    monkeypatch.setattr(plugin_manager, "get_plugin_loader", lambda: PluginLoader([]))
    fields = dict(version="1.0.0", display_name="x", description="x", author="a", entry_point="cap_host.main")
    PluginRegistry().register(_FailsToShutDown(PluginManifest(name=_NAME, capabilities=["kb:read"], **fields)))
    await _approve()
    await CapabilityChecker().admit(_NAME, [PluginCapability.KB_READ], trusted=True)

    answer = await plugin_manager.unload_plugin(_NAME, admin_check=True, user=_ADMIN)

    assert answer["message"].endswith(plugin_refusals.SHUTDOWN_FAILED)
    assert PluginRegistry().get_plugin(_NAME) is None
    assert await _held() == []
    assert CapabilityChecker().get_granted_capabilities(_NAME) == []


@pytest.mark.parametrize(
    "register",
    [
        lambda: observers.register(object()),
        lambda: register_internal_origin_provider(lambda: []),
        lambda: file_types.register(
            FileType(
                name="cap_x",
                category=sorted(TEXT_CATEGORIES)[0],
                extensions=(".capx",),
                media_types=("x/capx",),
                read=lambda b, n: b,
            )
        ),
    ],
    ids=["model observer", "internal origin", "file type"],
)
@pytest.mark.asyncio
async def test_a_store_of_the_base_refuses_an_ungranted_package(redis, register) -> None:
    await CapabilityChecker().admit(_NAME, [], trusted=False)

    with registering_for_plugin(_NAME), pytest.raises(CapabilityError):
        register()
