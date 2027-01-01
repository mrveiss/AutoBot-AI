# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Each of these reads as many statements for 10 rows as for 1, against a real SQLite database (#18118)."""

from __future__ import annotations

import sys
import types
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _real_orm_import import (  # noqa: E402
    REAL_MODULES,
    SLM_ROOT,
    import_modules_with_real_orm,
    real_modules_swapped,
)

from autobot_shared.testkit.statement_count import count_statements, read_statements  # noqa: E402

_API = ("api.code_source", "api.code_sync", "api.errors", "api.nodes", "api.setup_wizard", "api.tls")
_NODE_EVENTS = {"services.node_events": SLM_ROOT / "services" / "node_events.py"}
_, code_source, code_sync, errors, nodes, setup_wizard, tls = import_modules_with_real_orm(_API, _NODE_EVENTS)
models = REAL_MODULES["models.database"]
schemas = REAL_MODULES["models.schemas"]
with real_modules_swapped():
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

ROWS = (1, 10)


@pytest_asyncio.fixture
async def fleet(tmp_path, monkeypatch):
    """(engine, session factory) over a fresh database; ``services.database`` answers with it."""
    with real_modules_swapped():
        url = f"sqlite+aiosqlite:///{tmp_path / 'slm.db'}"
        engine = create_async_engine(url)  # canonical: ignore py-adhoc-db-engine (test-local engine)
        async with engine.begin() as conn:
            await conn.run_sync(models.Base.metadata.create_all)
        maker = async_sessionmaker(  # canonical: ignore py-adhoc-db-engine (test-local factory)
            engine, expire_on_commit=False
        )
        database = types.ModuleType("services.database")
        database.db_service = types.SimpleNamespace(session=maker)
        monkeypatch.setitem(sys.modules, "services.database", database)
        monkeypatch.setattr(setup_wizard, "db_service", database.db_service)
        yield engine, maker
        await engine.dispose()


async def _store(maker, *rows) -> None:
    async with maker() as db:
        db.add_all(rows)
        await db.commit()


def _node(node_id: str):
    address = f"{node_id}.example.test"
    return models.Node(node_id=node_id, hostname=node_id, ip_address=address, status="online")


def _role(node_id: str, name: str, status: str = "active"):
    return models.NodeRole(node_id=node_id, role_name=name, status=status)


@pytest.mark.asyncio
async def test_expiring_certificates_read_their_nodes_at_once(fleet, monkeypatch) -> None:
    engine, maker = fleet
    counts = []
    for rows in ROWS:
        ids = [f"tls{rows}-{n}" for n in range(rows)]
        await _store(maker, *[_node(i) for i in ids])
        credentials = [
            types.SimpleNamespace(
                credential_id=i, node_id=i, name=i, tls_common_name=i, tls_expires_at=None, is_active=True
            )
            for i in reversed(ids)
        ]
        service = types.SimpleNamespace(get_expiring_certificates=AsyncMock(return_value=credentials))
        monkeypatch.setattr(tls, "get_tls_credential_service", lambda: service)
        async with maker() as db:
            with count_statements(engine) as sent:
                answer = await tls.list_expiring_certificates(db=db, _={}, days=30)
        assert [e.hostname for e in answer.endpoints] == ids[::-1]
        counts.append(len(sent))
    assert counts == [1, 1]


@pytest.mark.asyncio
async def test_fleet_sync_job_list_reads_the_node_states_at_once(fleet) -> None:
    engine, maker = fleet
    counts, stored = [], 0
    for rows in ROWS:
        for n in range(stored, rows):
            job = models.FleetSyncJob(job_id=f"j{n}", status="completed", strategy="rolling", total_nodes=1)
            state = models.FleetSyncNodeState(job_id=f"j{n}", node_id=f"n{n}", hostname=f"h{n}", status="success")
            await _store(maker, job, state)
        stored = rows
        with real_modules_swapped(), count_statements(engine) as sent:
            jobs = await code_sync._list_jobs_from_db(limit=rows)
        assert {job.job_id: [s.node_id for s in job.nodes] for job in jobs} == {f"j{n}": [f"n{n}"] for n in range(rows)}
        counts.append(len(sent))
    assert counts == [2, 2]


@pytest.mark.asyncio
async def test_top_errors_read_the_affected_nodes_at_once(fleet) -> None:
    engine, maker = fleet
    counts, stored = [], 0
    for rows in ROWS:
        events = [
            models.NodeEvent(
                event_id=f"e{n}",
                node_id=f"n{n}",
                event_type="fault",
                severity="error",
                message=f"m{n}",
                created_at=datetime.now(timezone.utc),
            )
            for n in range(stored, rows)
        ]
        await _store(maker, *events)
        stored = rows
        async with maker() as db:
            with count_statements(engine) as sent:
                answer = await errors.get_top_errors(db=db, _={}, hours=24, limit=50)
        assert {e.message: e.affected_nodes for e in answer.errors} == {f"m{n}": [f"n{n}"] for n in range(rows)}
        counts.append(len(sent))
    assert counts == [2, 2]


@pytest.mark.asyncio
async def test_changed_roles_mark_their_nodes_with_the_same_reads(fleet) -> None:
    engine, maker = fleet
    counts = []
    for rows in ROWS:
        ids = [f"c{rows}-{n}" for n in range(rows)]
        names = [f"role{rows}-{n}" for n in range(rows)]
        await _store(maker, *[_node(i) for i in ids], *[_role(i, name) for i, name in zip(ids, names)])
        async with maker() as db:
            with count_statements(engine) as sent:
                assert await code_source._mark_roles_outdated(db, "source", "abc", names) == rows
            await db.commit()
        counts.append(len(read_statements(sent)))
        async with maker() as db:
            with count_statements(engine) as sent:
                assert await code_source._mark_role_nodes_outdated(db, names[0], "def", "/cache") == 1
            await db.commit()
    assert counts == [3, 3]


@pytest.mark.asyncio
async def test_role_package_upload_marks_many_nodes_with_the_same_reads(fleet) -> None:
    engine, maker = fleet
    counts = []
    for rows in ROWS:
        ids = [f"u{rows}-{n}" for n in range(rows)]
        await _store(maker, *[_node(i) for i in ids], *[_role(i, f"pack{rows}") for i in ids])
        for commit in ("new", "newer"):  # inserts the version rows, then updates them
            async with maker() as db:
                with count_statements(engine) as sent:
                    marked = await code_source._mark_role_nodes_outdated(db, f"pack{rows}", commit, "/cache")
                await db.commit()
            assert marked == rows
            counts.append(len(read_statements(sent)))
    assert counts == [3, 3, 3, 3]


@pytest.mark.asyncio
async def test_role_report_reads_the_assignments_at_once(fleet, monkeypatch) -> None:
    engine, maker = fleet
    provisioning = types.SimpleNamespace(provisioner_holds=AsyncMock(return_value=False))
    monkeypatch.setitem(sys.modules, "services.pending_role_provisioning", provisioning)
    counts = []
    for rows in ROWS:
        names = [f"r{n}" for n in range(rows)]
        await _store(maker, *[_role(f"rep{rows}", name, "inactive") for name in names])
        report = {name: {"status": "active", "version": "1"} for name in [*names, "unassigned"]}
        async with maker() as db:
            with real_modules_swapped(), count_statements(engine) as sent:
                await nodes._process_role_report(db, f"rep{rows}", report)
            await db.commit()
        counts.append(len(read_statements(sent)))
    assert counts == [1, 1]


@pytest.mark.asyncio
async def test_registering_a_node_checks_its_roles_at_once(fleet) -> None:
    engine, maker = fleet
    counts = []
    for rows in ROWS:
        node = schemas.NodeCreate(
            hostname=f"web{rows}",
            ansible_name=f"web{rows}",
            ip_address=f"192.0.2.{rows}",
            import_existing=True,
            auth_method="key",
            roles=[f"r{n}" for n in range(rows)],
        )
        async with maker() as db:
            with real_modules_swapped(), count_statements(engine) as sent:
                await nodes.create_node(node_data=node, db=db, _={})
        counts.append(len(read_statements(sent)))
    assert counts[0] == counts[1]


@pytest.mark.asyncio
async def test_wizard_closes_its_deployments_with_one_read(fleet) -> None:
    engine, maker = fleet
    counts = []
    for rows in ROWS:
        runs = {f"w{rows}-{n}": f"d{rows}-{n}" for n in range(rows)}
        await _store(
            maker,
            *[models.Deployment(deployment_id=d, node_id=n, roles=[], status="in_progress") for n, d in runs.items()],
        )
        with real_modules_swapped(), count_statements(engine) as sent:
            await setup_wizard._complete_wizard_deployments(runs, True, "done", None, None)
        counts.append(len(read_statements(sent)))
    assert counts == [1, 1]


@pytest.mark.asyncio
async def test_wizard_validation_reads_all_roles_at_once(fleet) -> None:
    engine, maker = fleet
    counts, stored = [], 0
    for rows in ROWS:
        await _store(maker, *[_role("val", f"v{n}", "inactive") for n in range(stored, rows)])
        stored = rows
        with real_modules_swapped(), count_statements(engine) as sent:
            answer = await setup_wizard.validate_fleet(_={})
        assert sorted(answer["missing_required_roles"]) == sorted(f"v{n}" for n in range(rows))
        counts.append(len(sent))
    assert counts[0] == counts[1]
