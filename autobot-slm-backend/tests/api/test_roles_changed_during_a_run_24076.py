# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A role that changes while a playbook runs is still there afterwards, and two runs on a node take turns (#24076).

Real rows in a database file, so that another session's commit is one the run has not seen. Only the playbooks and
the ssh commands are stood in for; each stand-in changes a node the way the node page would, in a session of its own.
"""

from __future__ import annotations

import asyncio
import contextlib
import sys
import tempfile
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _real_orm_import import (  # noqa: E402
    REAL_MODULES,
    SLM_ROOT,
    import_modules_with_real_orm,
    real_modules_swapped,
)

_SERVICES = ("node_run", "deployment", "blue_green", "reconciler")


def _load() -> tuple:
    """The four modules against the real ORM. Two of them make a path of ``settings.ansible_dir`` at import."""
    settings = sys.modules["config"].settings
    before = settings.ansible_dir
    settings.ansible_dir = str(Path(tempfile.gettempdir()) / "autobot-slm-test-ansible")
    try:
        files = {f"services.{name}": SLM_ROOT / "services" / f"{name}.py" for name in _SERVICES}
        return import_modules_with_real_orm((), files)
    finally:
        settings.ansible_dir = before


_node_run, _deployment, _blue_green, _reconciler = _load()
_db = REAL_MODULES["models.database"]
with real_modules_swapped():
    from sqlalchemy import select
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


class _Fleet:
    """The database, with the two things a person does on the node page."""

    def __init__(self, maker) -> None:
        self.session = maker

    async def store(self, *rows) -> None:
        async with self.session() as db:
            db.add_all(rows)
            await db.commit()

    async def roles(self, node_id: str) -> list[str]:
        async with self.session() as db:
            return sorted((await _node(db, node_id)).roles)

    async def set_roles(self, node_id: str, *roles: str) -> None:
        async with self.session() as db:
            (await _node(db, node_id)).roles = list(roles)
            await db.commit()


async def _node(db, node_id: str):
    return (await db.execute(select(_db.Node).where(_db.Node.node_id == node_id))).scalar_one()


def _node_row(node_id: str, *roles: str):
    return _db.Node(node_id=node_id, hostname=node_id, ip_address=f"{node_id}.example.test", roles=list(roles))


@pytest.fixture
async def fleet(tmp_path, monkeypatch):
    with real_modules_swapped():
        url = f"sqlite+aiosqlite:///{tmp_path / 'slm.db'}"
        engine = create_async_engine(url)  # canonical: ignore py-adhoc-db-engine (test-local engine)
        async with engine.begin() as conn:
            await conn.run_sync(_db.Base.metadata.create_all)
        maker = async_sessionmaker(  # canonical: ignore py-adhoc-db-engine (test-local factory)
            engine, expire_on_commit=False
        )
        database = types.ModuleType("services.database")
        database.db_service = types.SimpleNamespace(session=maker)
        monkeypatch.setitem(sys.modules, "services.database", database)
        yield _Fleet(maker)
        await engine.dispose()


def _deployment_row(deployment_id: str, *roles: str, status: str = "pending"):
    return _db.Deployment(deployment_id=deployment_id, node_id="one", roles=list(roles), status=status)


async def _status(fleet: _Fleet, deployment_id: str) -> str:
    async with fleet.session() as db:
        found = select(_db.Deployment.status).where(_db.Deployment.deployment_id == deployment_id)
        return (await db.execute(found)).scalar_one()


# --- a deployment ------------------------------------------------------------------------------


async def test_a_role_that_changed_during_a_deployment_stays_as_it_was_changed(fleet) -> None:
    await fleet.store(_node_row("one", "backend", "redis"), _deployment_row("d1", "frontend"))
    service = _deployment.DeploymentService()

    async def playbook(*_args, **_kwargs) -> str:
        await fleet.set_roles("one", "backend", "npu-worker")  # one role assigned, one removed
        return "ok"

    service._execute_ansible_playbook = playbook
    await service._run_deployment("d1")

    assert await _status(fleet, "d1") == "completed"
    assert await fleet.roles("one") == ["backend", "frontend", "npu-worker"]


async def test_a_failed_deployment_changes_no_role(fleet) -> None:
    await fleet.store(_node_row("one", "backend"), _deployment_row("d1", "frontend"))
    service = _deployment.DeploymentService()
    service._execute_ansible_playbook = AsyncMock(side_effect=RuntimeError("the playbook failed"))
    await service._run_deployment("d1")

    assert await _status(fleet, "d1") == "failed"
    assert await fleet.roles("one") == ["backend"]


async def test_undoing_a_deployment_keeps_a_role_that_was_assigned_meanwhile(fleet) -> None:
    await fleet.store(_node_row("one", "backend", "frontend"), _deployment_row("d1", "frontend", status="completed"))
    async with fleet.session() as db:
        node = await _node(db, "one")  # held, so the session goes on answering with this copy
        await fleet.set_roles("one", "backend", "frontend", "npu-worker")
        await _deployment.DeploymentService().rollback_deployment(db, "d1")
        assert node.roles == ["backend", "npu-worker"]

    assert await fleet.roles("one") == ["backend", "npu-worker"]


async def test_undoing_a_deployment_keeps_a_role_that_the_node_had_before_it(fleet) -> None:
    await fleet.store(_node_row("one", "redis"), _deployment_row("d1", "redis", "frontend"))
    service = _deployment.DeploymentService()
    service._execute_ansible_playbook = AsyncMock(return_value="ok")
    await service._run_deployment("d1")
    assert await fleet.roles("one") == ["frontend", "redis"]

    async with fleet.session() as db:
        await service.rollback_deployment(db, "d1")
    assert await fleet.roles("one") == ["redis"]


async def test_the_automatic_rollback_keeps_a_role_that_was_assigned_meanwhile(fleet) -> None:
    await fleet.store(_node_row("one", "backend", "frontend"), _deployment_row("d1", "frontend", status="completed"))
    async with fleet.session() as db:
        node = await _node(db, "one")
        deployment = (await db.execute(select(_db.Deployment))).scalar_one()
        await fleet.set_roles("one", "backend", "frontend", "npu-worker")
        service = _reconciler.ReconcilerService.__new__(_reconciler.ReconcilerService)
        assert await service._perform_auto_rollback(db, deployment, node) is True

    assert await fleet.roles("one") == ["backend", "npu-worker"]


def _later(minutes: int) -> datetime:
    return datetime.now(timezone.utc) + timedelta(minutes=minutes)


async def test_the_automatic_rollback_names_only_the_roles_it_took_away(fleet) -> None:
    row = _deployment_row("d1", "redis", "frontend", status="completed")
    row.extra_data = {_node_run.BROUGHT_ROLES: ["frontend"]}
    await fleet.store(_node_row("one", "redis", "frontend"), row)
    async with fleet.session() as db:
        deployment = (await db.execute(select(_db.Deployment))).scalar_one()
        service = _reconciler.ReconcilerService.__new__(_reconciler.ReconcilerService)
        service._broadcast_rollback_event = AsyncMock()
        node = await _node(db, "one")
        done = await service._perform_auto_rollback(db, deployment, node)
        await service._handle_rollback_result(db, node, deployment, done)
        event = (await db.execute(select(_db.NodeEvent))).scalar_one()

    assert event.details["roles_removed"] == ["frontend"]
    assert await fleet.roles("one") == ["redis"]


async def test_undoing_a_deployment_keeps_a_role_that_a_later_run_needs(fleet) -> None:
    first = _deployment_row("d1", "frontend", "backend", "redis", status="completed")
    second = _deployment_row("d2", "frontend", status="completed")
    second.completed_at = _later(5)
    waiting = _deployment_row("d3", "backend")
    await fleet.store(_node_row("one", "frontend", "backend", "redis"), first, second, waiting)
    async with fleet.session() as db:
        await _deployment.DeploymentService().rollback_deployment(db, "d1")
    assert await fleet.roles("one") == ["backend", "frontend"]


async def test_an_enrollment_does_not_run_on_a_node_that_was_taken_out_while_it_waited(fleet) -> None:
    row = _node_row("one")
    row.status = "pending"
    await fleet.store(row)
    service = _deployment.DeploymentService()
    service._execute_enrollment_playbook = AsyncMock(return_value="ok")
    async with fleet.session() as db, fleet.session() as other, asyncio.timeout(10):
        async with _node_run.node_turn(other, await _node(other, "one")):
            enrollment = asyncio.create_task(service.enroll_node(db, "one"))
            done, _waiting = await asyncio.wait({enrollment}, timeout=0.3)
            assert not done
            async with fleet.session() as person:
                (await _node(person, "one")).status = "decommissioned"
                await person.commit()
        assert await enrollment == (False, "Cannot enroll node in status: decommissioned")

    service._execute_enrollment_playbook.assert_not_awaited()
    async with fleet.session() as db:
        assert (await _node(db, "one")).status == "decommissioned"


async def test_the_roles_are_read_under_a_row_lock(fleet) -> None:
    """SQLite has no row locks, so the statement itself is read here, as PostgreSQL gets it."""
    statements: list[str] = []

    async def execute(statement):
        statements.append(str(statement.compile(dialect=postgresql.dialect())))
        return types.SimpleNamespace(scalar_one_or_none=lambda: _node_row("one", "redis"))

    await _node_run.change_declared_roles(types.SimpleNamespace(execute=execute), "one", add=["frontend"])
    assert len(statements) == 1 and statements[0].rstrip().endswith("FOR UPDATE")


async def test_no_role_moves_to_a_node_that_is_gone(fleet) -> None:
    await fleet.store(_node_row("blue", "frontend"))
    async with fleet.session() as db:
        with pytest.raises(RuntimeError, match="green is gone"):
            await _node_run.move_declared_roles(
                db, source="blue", leaving=["frontend"], target="green", joining=["frontend"]
            )
        await db.commit()  # as the error path of a run does
    assert await fleet.roles("blue") == ["frontend"]


async def test_a_move_within_one_node_changes_nothing(fleet) -> None:
    await fleet.store(_node_row("one", "backend", "frontend"))
    async with fleet.session() as db:
        await _node_run.move_declared_roles(db, source="one", leaving=["frontend"], target="one", joining=["frontend"])
        await db.commit()
    assert await fleet.roles("one") == ["backend", "frontend"]


# --- blue and green ----------------------------------------------------------------------------


def _blue_green_row(**changed):
    row = {"bg_deployment_id": "bg", "blue_node_id": "blue", "green_node_id": "green"}
    row |= {"blue_roles": ["frontend"], "green_original_roles": ["redis"], "borrowed_roles": ["frontend"]}
    return _db.BlueGreenDeployment(**(row | changed))


@contextlib.asynccontextmanager
async def _blue_green_run(fleet: _Fleet):
    """The service, a session that has read both nodes, as a run has, and the stored deployment."""
    async with fleet.session() as db:
        nodes = [await _node(db, "blue"), await _node(db, "green")]
        yield _blue_green.BlueGreenService(), db, (await db.execute(select(_db.BlueGreenDeployment))).scalar_one()
        assert len(nodes) == 2  # held until here


async def test_the_switch_keeps_what_was_assigned_to_either_node_meanwhile(fleet) -> None:
    await fleet.store(_node_row("blue", "backend", "frontend"), _node_row("green", "redis"), _blue_green_row())

    async def stop(*_args) -> list[str]:
        await fleet.set_roles("blue", "backend", "frontend", "npu-worker")
        await fleet.set_roles("green", "redis", "ai-stack")
        return []

    async with _blue_green_run(fleet) as (service, db, deployment):
        service._stop_role_services = stop
        await service._phase_switch_traffic(db, deployment, "bg")

    assert await fleet.roles("blue") == ["backend", "npu-worker"]
    assert await fleet.roles("green") == ["ai-stack", "frontend", "redis"]


async def test_the_rollback_takes_back_only_what_was_borrowed(fleet) -> None:
    await fleet.store(_node_row("blue", "backend"), _node_row("green", "redis", "frontend"), _blue_green_row())

    async def deploy(*_args) -> bool:
        await fleet.set_roles("blue", "backend", "npu-worker")
        await fleet.set_roles("green", "redis", "frontend", "ai-stack")
        return True

    async with _blue_green_run(fleet) as (service, db, deployment):
        service._stop_role_services = AsyncMock()
        service._deploy_roles_to_node = deploy
        await service._rollback_restore_blue(db, deployment)

    assert await fleet.roles("blue") == ["backend", "frontend", "npu-worker"]
    assert await fleet.roles("green") == ["ai-stack", "redis"]


async def test_a_purge_keeps_a_role_that_was_assigned_meanwhile(fleet) -> None:
    await fleet.store(_node_row("blue", "backend", "frontend"), _node_row("green"), _blue_green_row())

    async def purge(*_args) -> bool:
        await fleet.set_roles("blue", "backend", "frontend", "npu-worker")
        return True

    async with _blue_green_run(fleet) as (service, db, _deployment_record):
        service._get_role_services = lambda *_args: []
        service._execute_purge_playbook = purge
        done, _message, _stopped = await service.purge_roles(db, "blue", ["frontend"])

    assert done is True
    assert await fleet.roles("blue") == ["backend", "npu-worker"]


async def test_the_clean_up_leaves_a_role_that_was_assigned_anew(fleet) -> None:
    row = _blue_green_row(borrowed_roles=["frontend", "ai-stack"])
    await fleet.store(_node_row("blue"), _node_row("green", "redis", "frontend"), row)

    async with _blue_green_run(fleet) as (service, db, deployment):
        service._stop_role_services = AsyncMock(return_value=[])
        service._execute_purge_playbook = AsyncMock(return_value=True)
        await service._rollback_cleanup_green(db, deployment)
        assert service._stop_role_services.await_args.args[1] == ["ai-stack"]
        assert service._execute_purge_playbook.await_args.args[-1] == ["ai-stack"]

    assert await fleet.roles("green") == ["frontend", "redis"]


async def test_a_role_assigned_while_its_clean_up_runs_stays_assigned_and_is_named(fleet) -> None:
    await fleet.store(_node_row("blue"), _node_row("green", "redis"), _blue_green_row())

    async def purge(*_args) -> bool:
        await fleet.set_roles("green", "redis", "frontend")
        return True

    async with _blue_green_run(fleet) as (service, db, deployment):
        service._stop_role_services = AsyncMock(return_value=[])
        service._execute_purge_playbook = purge
        await service._rollback_cleanup_green(db, deployment)
        assert "Assigned during the purge, deploy again: frontend" in deployment.error

    assert await fleet.roles("green") == ["frontend", "redis"]


async def test_a_deployment_cut_short_by_a_cancel_is_undone_on_green(fleet) -> None:
    """The playbook may have installed the role before the cancel, so the rollback must know of it."""
    await fleet.store(_node_row("blue", "frontend"), _node_row("green", "redis"), _blue_green_row(borrowed_roles=[]))
    started, declared = asyncio.Event(), []

    async def deploy(node, _roles) -> bool:
        if node.node_id == "green":
            declared.append(await fleet.roles("green"))  # before the playbook, so nobody can assign one beside it
            started.set()
            await asyncio.Event().wait()  # until the rollback cancels it
        return True

    service = _blue_green.BlueGreenService()
    service._deploy_roles_to_node = deploy
    service._stop_role_services = AsyncMock(return_value=[])
    service._execute_purge_playbook = AsyncMock(return_value=True)
    service._broadcast_deployment_event = AsyncMock()
    service._running_deployments["bg"] = asyncio.create_task(service._execute_deployment("bg"))
    async with asyncio.timeout(10):
        await started.wait()
        async with fleet.session() as db:
            assert (await service.rollback(db, "bg"))[0] is True
            undoing = service._running_deployments["bg"]
        await undoing

    assert declared == [["frontend", "redis"]]
    assert service._execute_purge_playbook.await_args.args[-1] == ["frontend"]
    assert await fleet.roles("green") == ["redis"]
    async with fleet.session() as db:
        assert (await db.execute(select(_db.BlueGreenDeployment.status))).scalar_one() == "rolled_back"


async def test_the_rollback_leaves_a_borrowed_role_that_a_later_deployment_needs(fleet) -> None:
    later = _blue_green_row(bg_deployment_id="later", blue_node_id="other", blue_roles=["ai-stack"], borrowed_roles=[])
    later.status, later.completed_at = "completed", _later(5)
    row = _blue_green_row(blue_roles=["frontend", "ai-stack"], borrowed_roles=["ai-stack", "frontend"])
    await fleet.store(_node_row("blue"), _node_row("green", "frontend", "ai-stack"), row, later)
    service = _blue_green.BlueGreenService()
    service._deploy_roles_to_node = AsyncMock(return_value=True)
    service._stop_role_services = AsyncMock(return_value=[])
    service._execute_purge_playbook = AsyncMock(return_value=True)
    service._broadcast_deployment_event = AsyncMock()
    await service._execute_rollback("bg")

    assert await fleet.roles("green") == ["ai-stack"]
    assert service._execute_purge_playbook.await_args.args[-1] == ["frontend"]
    assert all("ai-stack" not in call.args[1] for call in service._stop_role_services.await_args_list)


async def test_two_rollback_requests_at_the_same_time_start_one_rollback(fleet) -> None:
    await fleet.store(_node_row("blue"), _node_row("green", "frontend"), _blue_green_row(status="active"))
    service, undone = _blue_green.BlueGreenService(), []

    async def undo(bg_deployment_id: str) -> None:
        undone.append(bg_deployment_id)

    service._execute_rollback = undo
    async with fleet.session() as one, fleet.session() as two:
        held = [await service._get_deployment(db, "bg") for db in (one, two)]
        assert [row.status for row in held] == ["active", "active"]
        answers = [(await service.rollback(db, "bg"))[0] for db in (one, two)]
        await asyncio.sleep(0)

    assert answers == [True, False]
    assert undone == ["bg"]


async def test_a_rollback_request_reads_the_status_under_a_row_lock() -> None:
    statements: list[str] = []

    async def execute(statement):
        statements.append(str(statement.compile(dialect=postgresql.dialect())))
        return types.SimpleNamespace(scalar_one_or_none=lambda: None)

    answer = await _blue_green.BlueGreenService().rollback(types.SimpleNamespace(execute=execute), "bg")
    assert answer == (False, "Deployment not found")
    assert len(statements) == 1 and statements[0].rstrip().endswith("FOR UPDATE")


async def test_a_clean_up_that_fails_is_named_on_the_deployment(fleet) -> None:
    await fleet.store(_node_row("blue"), _node_row("green", "redis"), _blue_green_row(error="the health check failed"))

    async with _blue_green_run(fleet) as (service, db, deployment):
        service._stop_role_services = AsyncMock(return_value=[])
        service._execute_purge_playbook = AsyncMock(return_value=False)
        await service._rollback_cleanup_green(db, deployment)

    async with fleet.session() as db:
        error = (await db.execute(select(_db.BlueGreenDeployment.error))).scalar_one()
    assert error == "the health check failed; node green: Purge playbook failed, still installed: frontend"


async def test_a_manual_rollback_during_the_deployment_runs_once(fleet) -> None:
    await fleet.store(_node_row("blue", "frontend"), _node_row("green"), _blue_green_row(borrowed_roles=[]))
    started, undone = asyncio.Event(), []
    service = _blue_green.BlueGreenService()

    async def deploy(*_args) -> bool:
        started.set()
        await asyncio.Event().wait()  # until the rollback cancels it

    async def undo(bg_deployment_id: str) -> None:
        undone.append(bg_deployment_id)

    service._deploy_roles_to_node, service._execute_rollback = deploy, undo
    service._broadcast_deployment_event = AsyncMock()
    run = asyncio.create_task(service._execute_deployment("bg"))
    service._running_deployments["bg"] = run
    async with asyncio.timeout(10):
        await started.wait()
        async with fleet.session() as db:
            assert (await service.rollback(db, "bg"))[0] is True
            undoing = service._running_deployments["bg"]
        assert run.done(), "the rollback must not start beside the run that it undoes"
        await undoing

    assert undone == ["bg"]


async def test_a_role_that_green_has_already_is_not_borrowed(fleet) -> None:
    """A rollback stops and purges the borrowed roles, so one of green's own must not be among them.

    Green got it after the blue-green deployment was requested, so ``green_original_roles`` does not name it.
    """
    row = _blue_green_row(blue_roles=["frontend", "redis"], borrowed_roles=[], green_original_roles=[])
    await fleet.store(_node_row("blue", "frontend", "redis"), _node_row("green", "redis"), row)

    async with _blue_green_run(fleet) as (service, db, deployment):
        service._deploy_roles_to_node = AsyncMock(return_value=True)
        service._broadcast_deployment_event = AsyncMock()
        await service._phase_deploy_to_green(db, deployment, "bg")
        assert deployment.borrowed_roles == ["frontend"]

    assert await fleet.roles("green") == ["frontend", "redis"], "the next run on green must know the borrowed role"


async def test_a_blue_green_run_touches_no_service_before_its_turn(fleet) -> None:
    await fleet.store(_node_row("blue", "frontend"), _node_row("green", "redis", "frontend"), _blue_green_row())
    stopped: list[str] = []

    async def stop(node, _roles) -> list[str]:
        stopped.append(node.node_id)
        return []

    for name, node_id in (("switch", "blue"), ("rollback", "green"), ("purge", "blue")):
        async with _blue_green_run(fleet) as (service, db, deployment), fleet.session() as other:
            service._stop_role_services = stop
            service._deploy_roles_to_node = service._execute_purge_playbook = AsyncMock(return_value=True)
            runs = {
                "switch": lambda: service._phase_switch_traffic(db, deployment, "bg"),
                "rollback": lambda: service._rollback_restore_blue(db, deployment),
                "purge": lambda: service.purge_roles(db, "blue", ["frontend"]),
            }
            async with _node_run.node_turn(other, await _node(other, node_id)):
                task = asyncio.create_task(runs[name]())
                done, _waiting = await asyncio.wait({task}, timeout=0.3)
                assert not done and stopped == [], name
            async with asyncio.timeout(10):
                await task
        assert stopped == [node_id], name
        stopped.clear()


# --- two runs on one node ----------------------------------------------------------------------


async def test_two_deployments_to_one_node_run_one_after_the_other(fleet, monkeypatch) -> None:
    await fleet.store(_node_row("one", "backend"), _deployment_row("d1", "frontend"), _deployment_row("d2", "redis"))
    service = _deployment.DeploymentService()
    both_are_there, seen, arrived = asyncio.Event(), [], []

    def turn(db, node):
        arrived.append(node.node_id)
        if len(arrived) == 2:
            both_are_there.set()
        return _node_run.node_turn(db, node)

    async def playbook(node, roles, **_kwargs) -> str:
        seen.append(("start", *roles, sorted(node.roles)))
        async with asyncio.timeout(10):
            await both_are_there.wait()
        for _turn_of_the_loop in range(20):  # without the turn, the other one starts here
            await asyncio.sleep(0)
        seen.append(("end", *roles))
        return "ok"

    monkeypatch.setattr(_deployment, "node_turn", turn)
    service._execute_ansible_playbook = playbook
    await asyncio.gather(service._run_deployment("d1"), service._run_deployment("d2"))

    first, second = seen[0][1], seen[2][1]
    assert {first, second} == {"frontend", "redis"}
    assert seen == [
        ("start", first, ["backend"]),
        ("end", first),
        ("start", second, sorted(["backend", first])),  # it knows the role that the first one brought
        ("end", second),
    ]
    assert await fleet.roles("one") == ["backend", "frontend", "redis"]


async def test_a_run_that_waits_holds_no_database_connection(fleet) -> None:
    await fleet.store(_node_row("one"))
    async with fleet.session() as db, fleet.session() as other:
        node, same = await _node(db, "one"), await _node(other, "one")

        async def second() -> None:
            async with _node_run.node_turn(other, same):
                pass

        async with _node_run.node_turn(db, node):
            assert other.in_transaction()
            task = asyncio.create_task(second())
            done, _waiting = await asyncio.wait({task}, timeout=0.3)
            assert not done and not other.in_transaction()
        async with asyncio.timeout(5):
            await task


async def test_runs_on_two_nodes_do_not_wait_for_each_other(fleet) -> None:
    await fleet.store(_node_row("one"), _node_row("two"))
    async with fleet.session() as db:
        one, two = await _node(db, "one"), await _node(db, "two")
        async with _node_run.node_turn(db, one):
            async with asyncio.timeout(5), _node_run.node_turn(db, two):
                pass


async def test_a_run_that_fails_gives_its_turn_back(fleet) -> None:
    await fleet.store(_node_row("one"))
    async with fleet.session() as db:
        node = await _node(db, "one")
        with pytest.raises(RuntimeError, match="the playbook failed"):
            async with _node_run.node_turn(db, node):
                raise RuntimeError("the playbook failed")
        async with asyncio.timeout(5), _node_run.node_turn(db, node):
            pass
