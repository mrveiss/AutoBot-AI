# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Reload requests become one scheduled backend restart; no module is re-imported in a worker (#22946)."""

import asyncio
import sys

import aiohttp
import pytest

from autobot_shared.backend_start_marker import BACKEND_UNIT
from autobot_shared.eventually import eventually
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
    monkeypatch.setattr(backend_restart, "RESPONSE_FLUSH_DELAY_SECONDS", 0)
    monkeypatch.setattr(backend_restart, "_pending", None)
    monkeypatch.setattr(backend_restart, "_lock", asyncio.Lock())
    return fake


@pytest.mark.asyncio
async def test_a_restart_is_sent_once_through_the_slm_service_action(slm):
    first = await backend_restart.schedule_backend_restart("first")
    second = await backend_restart.schedule_backend_restart("second")
    assert first.scheduled is True and second.scheduled is False, "a later request joins the pending restart"
    assert first.nodes == second.nodes == ("node-a",)
    await backend_restart._pending
    assert slm.actions == [("node-a", BACKEND_UNIT, "restart")]


@pytest.mark.asyncio
async def test_every_backend_node_is_restarted_and_named(slm):
    slm.owners = ["node-a", "node-b"]
    ticket = await backend_restart.schedule_backend_restart("x")
    await backend_restart._pending
    assert ticket.nodes == ("node-a", "node-b")
    assert "node-a, node-b" in ticket.describe()
    assert [a[0] for a in slm.actions] == ["node-a", "node-b"]


@pytest.mark.asyncio
async def test_concurrent_requests_schedule_exactly_one_restart(slm):
    tickets = await asyncio.gather(*(backend_restart.schedule_backend_restart("c") for _ in range(5)))
    await backend_restart._pending
    assert sum(t.scheduled for t in tickets) == 1
    assert len(slm.actions) == 1


@pytest.mark.asyncio
async def test_one_node_failing_does_not_skip_the_rest(slm):
    slm.owners = ["node-a", "node-b"]
    original = slm.node_service_action

    async def flaky(node_id, service, action):
        if node_id == "node-a":
            raise RuntimeError("down")
        return await original(node_id, service, action)

    slm.node_service_action = flaky
    await backend_restart.schedule_backend_restart("x")
    await backend_restart._pending
    assert slm.actions == [("node-b", BACKEND_UNIT, "restart")]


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
    ticket = await manager.reload_module("asyncio")
    assert ticket is not None and ticket.scheduled
    assert sys.modules["asyncio"] is before
    assert await manager.reload_module("not_registered") is None
    await backend_restart._pending
    assert len(slm.actions) == 1


@pytest.mark.asyncio
async def test_a_request_after_dispatch_started_gets_its_own_restart_pass(slm):
    gate = asyncio.Event()
    original = slm.node_service_action

    entered = asyncio.Event()

    async def held(node_id, service, action):
        entered.set()
        await gate.wait()  # the first pass is mid-dispatch until released
        return await original(node_id, service, action)

    slm.node_service_action = held
    first = await backend_restart.schedule_backend_restart("first")
    await eventually(entered.is_set)  # the first pass is now dispatching
    second = await backend_restart.schedule_backend_restart("second")
    assert first.scheduled and second.scheduled, "a request after dispatch started must not join the dispatched pass"
    gate.set()
    await backend_restart._pending
    assert len(slm.actions) == 2


@pytest.mark.asyncio
async def test_an_slm_lookup_failure_is_unavailable_not_an_internal_error(slm):
    async def down():
        raise aiohttp.ClientConnectionError("slm unreachable")

    slm.get_role_owners = down
    with pytest.raises(backend_restart.BackendRestartUnavailable):
        await backend_restart.schedule_backend_restart("x")


@pytest.mark.asyncio
async def test_a_b_c_queue_one_pass_behind_the_dispatched_one(slm):
    """A dispatches; B arrives mid-dispatch (own pass, behind A); C arrives before B dispatches and joins B."""
    gate = asyncio.Event()
    original = slm.node_service_action

    entered = asyncio.Event()

    async def held(node_id, service, action):
        entered.set()
        await gate.wait()
        return await original(node_id, service, action)

    slm.node_service_action = held
    a = await backend_restart.schedule_backend_restart("A")
    await eventually(entered.is_set)  # A is dispatching
    b = await backend_restart.schedule_backend_restart("B")
    c = await backend_restart.schedule_backend_restart("C")
    assert (a.scheduled, b.scheduled, c.scheduled) == (True, True, False)
    gate.set()
    await backend_restart._pending
    assert len(slm.actions) == 2, "A's pass and one shared pass for B and C"


@pytest.mark.asyncio
async def test_a_json_decode_error_from_the_slm_is_unavailable(slm):
    import json

    async def bad():
        raise json.JSONDecodeError("bad", "", 0)

    slm.get_role_owners = bad
    with pytest.raises(backend_restart.BackendRestartUnavailable):
        await backend_restart.schedule_backend_restart("x")
