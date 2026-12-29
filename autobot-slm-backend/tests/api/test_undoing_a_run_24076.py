# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Undoing a run takes away only what is certainly its own; a switch checks that green still has the roles (#24076)."""

from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _fleet_database import (  # noqa: E402
    blue_green,
    blue_green_row,
    db_models,
    deployment,
    deployment_row,
    fleet_fixture,
    node_row,
    node_run,
    read_node,
    reconciler,
    select,
)

fleet = fleet_fixture


def _assigned(node_id: str, role: str, kind: str, minutes: int):
    """The row that the node page writes for an assignment, *minutes* from now."""
    when = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    return db_models.NodeRole(node_id=node_id, role_name=role, assignment_type=kind, created_at=when)


@pytest.mark.parametrize(
    "kind, minutes, left",
    [
        ("manual", 5, ["frontend", "redis"]),  # taken off and assigned again after the run: a person's now
        ("manual", -5, ["redis"]),  # left over from an assignment before the run
        ("auto", 5, ["redis"]),  # only says that the role was found on the node
    ],
)
async def test_undoing_a_deployment_leaves_what_a_person_assigned_since(fleet, kind, minutes, left) -> None:
    row = deployment_row("d1", "frontend", status="completed")
    row.extra_data = {node_run.BROUGHT_ROLES: ["frontend"]}
    await fleet.store(node_row("one", "redis", "frontend"), row, _assigned("one", "frontend", kind, minutes))
    async with fleet.session() as db:
        await deployment.DeploymentService().rollback_deployment(db, "d1")
    assert await fleet.roles("one") == left


async def test_a_blue_green_rollback_neither_stops_nor_purges_what_a_person_assigned_since(fleet) -> None:
    row = blue_green_row(blue_roles=["frontend", "ai-stack"], borrowed_roles=["ai-stack", "frontend"])
    assigned = _assigned("green", "ai-stack", "manual", 5)
    await fleet.store(node_row("blue"), node_row("green", "frontend", "ai-stack"), row, assigned)
    service = blue_green.BlueGreenService()
    service._deploy_roles_to_node = AsyncMock(return_value=True)
    service._stop_role_services = AsyncMock(return_value=[])
    service._execute_purge_playbook = AsyncMock(return_value=True)
    service._broadcast_deployment_event = AsyncMock()
    await service._execute_rollback("bg")

    assert await fleet.roles("green") == ["ai-stack"]
    assert service._execute_purge_playbook.await_args.args[-1] == ["frontend"]
    assert all("ai-stack" not in call.args[1] for call in service._stop_role_services.await_args_list)


async def test_a_role_that_a_person_assigns_while_blue_is_restored_stays(fleet, monkeypatch) -> None:
    """The assignment is stored at the last moment before the nodes are locked."""
    await fleet.store(node_row("blue"), node_row("green", "frontend"), blue_green_row())
    service, lock_nodes, calls = blue_green.BlueGreenService(), node_run._stored_nodes, []

    async def assigned_before_the_lock(db, *node_ids):
        calls.append(node_ids)
        if len(calls) == 2:  # the first one is for the stop on green, the second one for the move
            await fleet.store(_assigned("green", "frontend", "manual", 5))
        return await lock_nodes(db, *node_ids)

    monkeypatch.setattr(node_run, "_stored_nodes", assigned_before_the_lock)
    service._deploy_roles_to_node = AsyncMock(return_value=True)
    service._stop_role_services = AsyncMock(return_value=[])
    service._execute_purge_playbook = AsyncMock(return_value=True)
    service._broadcast_deployment_event = AsyncMock()
    await service._execute_rollback("bg")

    assert (await fleet.roles("blue"), await fleet.roles("green")) == (["frontend"], ["frontend"])
    service._execute_purge_playbook.assert_not_awaited()


async def test_no_rollback_starts_while_a_completed_deployment_is_purged(fleet) -> None:
    row = blue_green_row(status=db_models.BlueGreenStatus.MONITORING.value, purge_on_complete=True)
    await fleet.store(node_row("blue", "frontend"), node_row("green", "frontend"), row)
    service, answers = blue_green.BlueGreenService(), []

    async def purge(*_args) -> None:
        async with fleet.session() as other:
            answers.append(await service.rollback(other, "bg"))

    service._purge_released = purge
    async with fleet.session() as db:
        done, _message = await service.complete_monitoring(db, "bg")
    assert done is True
    assert answers == [(False, "Cannot rollback in status: completed")]


async def test_the_automatic_rollback_does_not_name_a_role_that_was_gone_already(fleet) -> None:
    row = deployment_row("d1", "frontend", "redis", status="completed")
    await fleet.store(node_row("one", "redis"), row)
    async with fleet.session() as db:
        stored = (await db.execute(select(db_models.Deployment))).scalar_one()
        service = reconciler.ReconcilerService.__new__(reconciler.ReconcilerService)
        assert await service._perform_auto_rollback(db, stored, await read_node(db, "one")) is True
        assert stored.extra_data["auto_rollback_roles"] == ["redis"]


async def test_a_switch_stops_nothing_when_green_lost_the_role_meanwhile(fleet) -> None:
    await fleet.store(node_row("blue", "frontend"), node_row("green", "frontend"), blue_green_row())
    service = blue_green.BlueGreenService()
    service._stop_role_services = AsyncMock(return_value=[])
    async with fleet.session() as db:
        green = await read_node(db, "green")  # held, so the run goes on answering with this copy
        run = (await db.execute(select(db_models.BlueGreenDeployment))).scalar_one()
        await fleet.set_roles("green")
        with pytest.raises(RuntimeError, match="node green no longer has: frontend"):
            await service._phase_switch_traffic(db, run, "bg")
        assert green.roles == []

    service._stop_role_services.assert_not_awaited()
    assert await fleet.roles("blue") == ["frontend"]


async def test_a_switch_waits_for_a_run_on_green_too(fleet) -> None:
    await fleet.store(node_row("blue", "frontend"), node_row("green", "frontend"), blue_green_row())
    service = blue_green.BlueGreenService()
    service._stop_role_services = AsyncMock(return_value=[])
    async with fleet.session() as db, fleet.session() as other, asyncio.timeout(10):
        run = (await db.execute(select(db_models.BlueGreenDeployment))).scalar_one()
        async with node_run.node_turn(other, await read_node(other, "green")):
            switch = asyncio.create_task(service._phase_switch_traffic(db, run, "bg"))
            done, _waiting = await asyncio.wait({switch}, timeout=0.3)
            assert not done
            service._stop_role_services.assert_not_awaited()
        await switch
    assert (await fleet.roles("blue"), await fleet.roles("green")) == ([], ["frontend"])


async def test_two_moves_in_opposite_directions_do_not_wait_for_each_other(fleet) -> None:
    await fleet.store(node_row("one", "frontend"), node_row("two", "frontend"))

    async def move(source: str, target: str) -> None:
        async with fleet.session() as db:
            nodes = {"source": await read_node(db, source), "target": await read_node(db, target)}
            async with node_run.move_turn(db, **nodes, roles=["frontend"]):
                for _turn_of_the_loop in range(5):
                    await asyncio.sleep(0)

    async with asyncio.timeout(10):
        await asyncio.gather(move("one", "two"), move("two", "one"))
