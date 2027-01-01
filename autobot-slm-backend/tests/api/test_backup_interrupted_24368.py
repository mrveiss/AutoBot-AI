# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A backup whose job ended with the server process is failed after the restart, not in progress (#24368)."""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services import backup_jobs
from services.startup_reconcile import startup_reconcile

sys.path.insert(0, str(Path(__file__).resolve().parent))
_real_orm = importlib.import_module("_real_orm_import")
_SVC = _real_orm.SLM_ROOT / "services"
_, _, backup_service = _real_orm.import_modules_with_real_orm(
    (),
    path_loaded={
        "services.service_restart": _SVC / "service_restart.py",
        "services.redis_restore": _SVC / "redis_restore.py",
        "services.backup": _SVC / "backup.py",
    },
)
_models = _real_orm.REAL_MODULES["models.database"]

with _real_orm.real_modules_swapped():
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


@pytest.fixture
async def db(monkeypatch):
    """A real in-memory database, which ``services.database`` hands out as well."""
    with _real_orm.real_modules_swapped():
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")  # canonical: ignore py-adhoc-db-engine
        async with engine.begin() as conn:
            await conn.run_sync(_models.Base.metadata.create_all)
    session = async_sessionmaker(engine, expire_on_commit=False)()  # canonical: ignore py-adhoc-db-engine

    @contextlib.asynccontextmanager
    async def _session():
        yield session

    _serve(monkeypatch, _session)
    monkeypatch.setitem(sys.modules, "api.code_sync", None)  # its import fails: that must not skip the backups
    try:
        yield session
    finally:
        await session.close()
        await engine.dispose()


def _serve(monkeypatch, session) -> None:
    database = SimpleNamespace(db_service=SimpleNamespace(session=session))
    monkeypatch.setitem(sys.modules, "services.database", database)


async def _start_server() -> None:
    with _real_orm.real_modules_swapped():
        await startup_reconcile()


async def _stored(db, backup_id: str, status: str):
    row = _models.Backup(backup_id=backup_id, node_id="n1", service_type="redis", status=status)
    db.add(row)
    await db.commit()
    return row


def _service():
    return backup_service.BackupService.__new__(backup_service.BackupService)


@pytest.mark.parametrize(
    ("status", "reason"),
    [("in_progress", "while this backup was being made"), ("pending", "before this backup started")],
)
async def test_after_a_restart_a_backup_without_a_job_is_failed_with_the_reason(db, status, reason):
    row = await _stored(db, f"lost-{status}", status)

    await _start_server()
    await db.refresh(row)

    assert row.status == "failed" and reason in row.error
    assert row.completed_at is not None


async def test_it_can_then_be_deleted_like_any_failed_backup(db):
    await _stored(db, "lost-deletable", "in_progress")
    refused, _ = await _service().delete_backup(db, "lost-deletable")

    await _start_server()
    ok, message = await _service().delete_backup(db, "lost-deletable")

    assert not refused and ok, message


async def test_a_backup_that_has_a_job_is_left_alone_and_still_refused(db):
    release, tasks = asyncio.Event(), []

    def _start(coro, name):
        tasks.append(asyncio.create_task(coro, name=name))
        return tasks[-1]

    row = _models.Backup(backup_id="running-24368", node_id="n1", service_type="redis", status="in_progress")
    await backup_jobs.commit_and_start(db, row, release.wait, _start)

    await _start_server()
    await db.refresh(row)
    ok, message = await _service().delete_backup(db, "running-24368")

    assert row.status == "in_progress"
    assert not ok and message == "Backup is in progress"
    release.set()
    await tasks[0]


@pytest.mark.parametrize("status", ["completed", "failed"])
async def test_a_backup_that_had_ended_keeps_its_state(db, status):
    row = await _stored(db, f"ended-{status}", status)

    await _start_server()
    await db.refresh(row)

    assert (row.status, row.error, row.completed_at) == (status, None, None)


async def test_the_server_starts_when_the_database_is_not_ready(monkeypatch):
    def _not_ready():
        raise OSError("database is not ready")

    later_step = AsyncMock()
    _serve(monkeypatch, _not_ready)
    code_sync = SimpleNamespace(
        reconcile_stale_fleet_sync_jobs=AsyncMock(return_value=0), resume_update_all_orchestration=later_step
    )
    monkeypatch.setitem(sys.modules, "api.code_sync", code_sync)

    await _start_server()

    later_step.assert_awaited_once()
