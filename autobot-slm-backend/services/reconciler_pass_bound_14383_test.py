# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A pass over many dead nodes ends within a bound that does not depend on how many there are (#14383).

These drive the real ``_attempt_remediation`` and ``_remediate_failed_services`` on a clock that only
moves when a restart or a heartbeat wait would take time. Also covered: every waiting node gets its
turn and still reaches the attempt limit (#14515), and one failing duty does not cost the others theirs.
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services import remediation_pass
from testkit.fake_async_session import FakeAsyncSession

_SLM_ROOT = Path(__file__).resolve().parent.parent
_TICK_S = 60
_ON = SimpleNamespace(value="true")


def _load_real_reconciler():
    spec = importlib.util.spec_from_file_location(
        "reconciler_under_pass_bound_14383_test", _SLM_ROOT / "services" / "reconciler.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


reconciler = _load_real_reconciler()
_ATTEMPT_S = reconciler.REMEDIATION_PLAYBOOK_TIMEOUT_S + reconciler.REMEDIATION_HEARTBEAT_WAIT_S
_NODE_BOUND_S = remediation_pass.REMEDIATION_PASS_BUDGET_S + _ATTEMPT_S


class _Clock:
    """Stands in for ``datetime`` in the reconciler and for ``monotonic`` in the pass."""

    def __init__(self) -> None:
        self.start = self.current = datetime.now(timezone.utc)

    def now(self, _tz=None) -> datetime:
        return self.current

    def monotonic(self) -> float:
        return (self.current - self.start).total_seconds()

    def advance(self, seconds: float) -> None:
        self.current += timedelta(seconds=seconds)


@pytest.fixture
def clock(monkeypatch) -> _Clock:
    fake = _Clock()
    monkeypatch.setattr(reconciler, "datetime", fake)
    monkeypatch.setitem(reconciler.run_within_budget.__globals__, "monotonic", fake.monotonic)
    monkeypatch.setattr(reconciler, "needs_agent_restart", lambda *_args: True)
    return fake


def _dead_node(node_id: str) -> SimpleNamespace:
    return SimpleNamespace(
        node_id=node_id, hostname=node_id, ansible_target=node_id, ip_address="node.example.test", status="degraded"
    )


def _service(clock: _Clock) -> tuple:
    """A reconciler whose restarts run to their limit and never bring a heartbeat back."""
    service = reconciler.ReconcilerService()
    service._is_remediation_suppressed = AsyncMock(return_value=False)
    restarted: list[str] = []

    async def _restart(target, unit, timeout_s, address):
        restarted.append(target if unit == "slm-agent" else unit)
        clock.advance(timeout_s)
        return True, None

    async def _no_heartbeat(*_args):
        clock.advance(reconciler.REMEDIATION_HEARTBEAT_WAIT_S)
        return False

    service._restart_service_via_ansible = _restart
    service._heartbeat_returned = _no_heartbeat
    return service, restarted


def _run(monkeypatch, duty, results: list) -> None:
    @asynccontextmanager
    async def _session():
        yield FakeAsyncSession(results=results)

    database = SimpleNamespace(db_service=SimpleNamespace(session=_session))
    monkeypatch.setitem(sys.modules, "services.database", database)
    asyncio.run(duty())


@pytest.mark.parametrize("count", [1, 5, 50])
def test_a_pass_over_dead_nodes_ends_within_the_bound(clock, monkeypatch, count):
    service, restarted = _service(clock)

    _run(monkeypatch, service._attempt_remediation, [[_ON], [_dead_node(f"n{i}") for i in range(count)]])

    assert restarted, "the pass restarted nothing, so its length proves nothing"
    assert clock.monotonic() <= _NODE_BOUND_S


def test_a_pass_over_failed_services_ends_within_the_bound(clock, monkeypatch):
    service, restarted = _service(clock)
    rows = [SimpleNamespace(node_id="n0", service_name=f"autobot-{i}", extra_data=None) for i in range(20)]
    node = SimpleNamespace(
        node_id="n0", hostname="n0", ansible_target="n0", ip_address="node.example.test", status="online"
    )

    _run(monkeypatch, service._remediate_failed_services, [[_ON], rows, *[[node]] * len(rows)])

    assert restarted
    bound = remediation_pass.REMEDIATION_PASS_BUDGET_S + reconciler.SERVICE_RESTART_PLAYBOOK_TIMEOUT_S
    assert clock.monotonic() <= bound


def test_every_dead_node_gets_its_turn_and_reaches_the_attempt_limit(clock, monkeypatch):
    """With the shortest expiry allowed, waiting for the other nodes must not wipe a node's count."""
    monkeypatch.setattr(reconciler, "REMEDIATION_TRACKER_EXPIRY_S", 1)
    service, restarted = _service(clock)
    nodes = [_dead_node(f"n{i}") for i in range(12)]

    for _ in range(len(nodes) * (reconciler.MAX_REMEDIATION_ATTEMPTS + 1)):
        _run(monkeypatch, service._attempt_remediation, [[_ON], nodes])
        clock.advance(_TICK_S)

    assert sorted(restarted[: len(nodes)]) == sorted(n.node_id for n in nodes), "a node was tried twice before another"
    assert all(service._remediation_tracker[n.node_id].get("exhausted") for n in nodes)
    assert len(restarted) == len(nodes) * reconciler.MAX_REMEDIATION_ATTEMPTS


def test_a_count_from_an_old_incident_still_expires_when_the_node_has_to_wait(clock, monkeypatch):
    service, restarted = _service(clock)
    long_ago = clock.now() - timedelta(seconds=reconciler._effective_tracker_expiry_s() + 1)
    service._remediation_tracker["old"] = {"count": 2, "last_attempt": long_ago}

    _run(monkeypatch, service._attempt_remediation, [[_ON], [_dead_node("old"), _dead_node("new")]])

    assert restarted == ["new"], "precondition: the node with the old count had to wait"
    assert service._remediation_tracker["old"]["count"] == 0


def _waiting_with_an_old_count(service, clock) -> list:
    """Two nodes the last pass selected; ``old`` has a count that only the waiting keeps from expiring."""
    long_ago = clock.now() - timedelta(seconds=reconciler._effective_tracker_expiry_s() + 1)
    service._remediation_tracker["old"] = {"count": 2, "last_attempt": long_ago}
    service._node_selection.select(["old", "new"])
    return [_dead_node("old"), _dead_node("new")]


def test_a_failed_pass_does_not_make_the_waiting_nodes_look_idle(clock, monkeypatch):
    service, _ = _service(clock)
    nodes = _waiting_with_an_old_count(service, clock)

    with pytest.raises(RuntimeError):
        _run(monkeypatch, service._attempt_remediation, [[_ON], RuntimeError("database gone for a moment")])
    _run(monkeypatch, service._attempt_remediation, [[_ON], nodes])

    assert service._remediation_tracker["old"]["count"] == 2


def test_a_node_missing_from_one_pass_is_still_waiting(clock, monkeypatch):
    service, _ = _service(clock)
    nodes = _waiting_with_an_old_count(service, clock)
    service._node_selection.select(["new"])  # one dropped ping: "old" was OFFLINE for this pass

    _run(monkeypatch, service._attempt_remediation, [[_ON], nodes])

    assert service._remediation_tracker["old"]["count"] == 2


def test_switching_remediation_off_ends_the_wait(clock, monkeypatch):
    service, _ = _service(clock)
    nodes = _waiting_with_an_old_count(service, clock)

    _run(monkeypatch, service._attempt_remediation, [[SimpleNamespace(value="false")]])
    _run(monkeypatch, service._attempt_remediation, [[_ON], nodes])

    assert service._remediation_tracker["old"]["count"] == 0


def test_a_node_whose_attempt_raises_gives_up_its_place(clock, monkeypatch):
    service, restarted = _service(clock)
    works = service._restart_service_via_ansible

    async def _raises_for_the_first(target, unit, timeout_s, address):
        if target == "bad":
            raise RuntimeError("simulated")
        return await works(target, unit, timeout_s, address)

    service._restart_service_via_ansible = _raises_for_the_first
    nodes = [_dead_node("bad"), _dead_node("good")]

    with pytest.raises(RuntimeError):
        _run(monkeypatch, service._attempt_remediation, [[_ON], nodes])
    _run(monkeypatch, service._attempt_remediation, [[_ON], nodes])

    assert restarted == ["good"]


def test_a_maintenance_window_opened_during_the_wait_is_respected(clock, monkeypatch):
    service, restarted = _service(clock)
    service._is_remediation_suppressed = AsyncMock(side_effect=[False, True])  # selected, then its turn

    _run(monkeypatch, service._attempt_remediation, [[_ON], [_dead_node("n0")]])

    assert restarted == []


def test_one_failing_duty_does_not_cost_the_others_their_turn():
    ran: list[str] = []

    async def _fails():
        raise RuntimeError("simulated")

    async def _works():
        ran.append("ran")

    asyncio.run(reconciler.run_duties((_fails, _works)))
    assert ran == ["ran"]


def test_a_cancelled_duty_stops_the_pass():
    """``stop()`` cancels the loop; that must not be logged and carried past."""
    later = AsyncMock()

    async def _cancelled():
        raise asyncio.CancelledError

    async def _drive():
        with pytest.raises(asyncio.CancelledError):
            await reconciler.run_duties((_cancelled, later))

    asyncio.run(_drive())
    later.assert_not_awaited()
