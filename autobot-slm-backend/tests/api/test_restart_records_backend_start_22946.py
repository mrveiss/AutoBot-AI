# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The node service restart records the backend's previous start before it restarts the unit (#22946)."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _real_orm_import import import_modules_with_real_orm  # noqa: E402

(_services_api,) = import_modules_with_real_orm(import_names=("api.services",))

_PRINCIPAL = {"admin": True, "role": "admin", "sub": "tester"}


@pytest.fixture
def calls(monkeypatch):
    order: list[tuple] = []
    node = SimpleNamespace(node_id="n1", hostname="alpha", ip_address="10.0.0.1")

    async def get_node(db, node_id):
        return node

    async def record(services):
        order.append(("record", list(services)))

    async def restart(node_arg, service_name, port):
        order.append(("restart", service_name))
        return True, "ok"

    async def noop(*args, **kwargs):
        return None

    monkeypatch.setattr(_services_api, "_get_node_or_404", get_node)
    monkeypatch.setattr(_services_api, "record_backend_start", record)
    monkeypatch.setattr(_services_api, "_perform_port_aware_restart", restart)
    monkeypatch.setattr(_services_api, "_update_service_after_restart", noop)
    monkeypatch.setattr(_services_api, "_notify_restart_result", noop)
    return order


@pytest.mark.asyncio
async def test_the_backend_unit_is_recorded_before_it_is_restarted(calls) -> None:
    result = await _services_api.restart_service("n1", "autobot-backend", object(), _PRINCIPAL)
    assert result.success
    assert calls == [("record", ["autobot-backend"]), ("restart", "autobot-backend")]


@pytest.mark.asyncio
async def test_another_service_is_passed_to_the_recorder_which_skips_it(calls) -> None:
    """The route hands every restart to ``record_backend_start``; it acts only on the backend unit."""
    await _services_api.restart_service("n1", "nginx", object(), _PRINCIPAL)
    assert calls[0] == ("record", ["nginx"])
    from services import sync_restart

    probed: list = []

    async def fail_probe():
        probed.append(True)

    sync_restart_probe = sync_restart._probe_and_record
    sync_restart._probe_and_record = fail_probe
    try:
        await sync_restart.record_backend_start(["nginx"])
    finally:
        sync_restart._probe_and_record = sync_restart_probe
    assert probed == [], "a non-backend service must not be probed"


async def test_a_refused_start_does_not_leave_the_service_stopped(monkeypatch):
    """#23746: a service with a known port is stopped and started again, so the start is asked about first."""

    def refuse(host, action, units):
        raise RuntimeError(f"{action} of {units[0]} on {host}: a copy is running")

    ran: list = []

    async def act(*_args):
        ran.append(_args)
        return True, "done"

    monkeypatch.setattr(_services_api, "refuse_blocked_action", refuse)
    monkeypatch.setattr(_services_api, "run_ansible_service_action", act)
    node = SimpleNamespace(ip_address="node.example.test")

    answer = await _services_api._perform_port_aware_restart(node, "unit-a", 1)

    assert answer == (False, "start of unit-a on node.example.test: a copy is running")
    assert ran == []
