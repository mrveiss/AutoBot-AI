# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Reload requests become one scheduled backend restart; no module is re-imported in a worker (#22946)."""

import asyncio
import sys

import pytest

from autobot_shared.backend_start_marker import BACKEND_UNIT
from services import backend_restart


class _FakeSlm:
    def __init__(self, owners):
        self.owners = owners
        self.actions = []

    async def get_role_owners(self):
        return {backend_restart.BACKEND_ROLE: self.owners}

    async def node_service_action(self, node_id, service, action):
        self.actions.append((node_id, service, action))
        return {"success": True}


@pytest.fixture
def slm(monkeypatch):
    fake = _FakeSlm(["node-a"])
    monkeypatch.setattr(backend_restart, "get_slm_client", lambda: fake)
    monkeypatch.setattr(backend_restart, "_RESPONSE_FLUSH_DELAY_S", 0)
    monkeypatch.setattr(backend_restart, "_pending", None)
    return fake


@pytest.mark.asyncio
async def test_a_restart_is_sent_once_through_the_slm_service_action(slm):
    assert await backend_restart.schedule_backend_restart("first") is True
    assert await backend_restart.schedule_backend_restart("second") is False, "requests coalesce"
    await backend_restart._pending
    assert slm.actions == [("node-a", BACKEND_UNIT, "restart")]


@pytest.mark.asyncio
async def test_no_backend_node_or_no_client_is_reported_not_swallowed(slm, monkeypatch):
    slm.owners = []
    with pytest.raises(backend_restart.BackendRestartUnavailable):
        await backend_restart.schedule_backend_restart("x")
    monkeypatch.setattr(backend_restart, "get_slm_client", lambda: None)
    with pytest.raises(backend_restart.BackendRestartUnavailable):
        await backend_restart.schedule_backend_restart("x")


@pytest.mark.asyncio
async def test_hot_reload_schedules_a_restart_and_leaves_sys_modules_alone(slm):
    from utils.hot_reload_manager import HotReloadManager

    manager = HotReloadManager()
    manager.watched_modules["asyncio"] = asyncio
    before = sys.modules["asyncio"]
    assert await manager.reload_module("asyncio") is True
    assert sys.modules["asyncio"] is before
    assert not await manager.reload_module("not_registered")
    await backend_restart._pending
    assert len(slm.actions) == 1
