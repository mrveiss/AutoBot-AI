# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""A fleet sync whose work died does not block the next one until the SLM restarts (#14863).

The job row stays "running" when the work ends without writing its result. The guard then refused every later sync.
It now looks at the live task and at the nodes' stamps, against a real database.
"""

from __future__ import annotations

import ast
import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _real_orm_import import (  # noqa: E402
    REAL_MODULES,
    SLM_ROOT,
    import_modules_with_real_orm,
    real_modules_swapped,
)

with real_modules_swapped():
    from sqlalchemy import select, text
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

(_guard,) = import_modules_with_real_orm(
    import_names=(),
    path_loaded={"services.fleet_sync_guard": SLM_ROOT / "services" / "fleet_sync_guard.py"},
)
_models = REAL_MODULES["models.database"]
_LONG_AGO = _guard.JOB_SILENCE_LIMIT_SECONDS + 600
_JUST_NOW = 0


def _before(seconds: int | None) -> datetime | None:
    """Computed when a test runs: the collection of a large suite may lie longer back than the limit."""
    return None if seconds is None else datetime.now(timezone.utc) - timedelta(seconds=seconds)


@pytest.fixture(autouse=True)
def _no_advisory_lock(monkeypatch) -> None:
    """PostgreSQL has the lock function, SQLite does not."""
    monkeypatch.setattr(_guard, "text", lambda _sql: text("SELECT :lock_id"))


async def _check(
    tasks: dict, node_started: int | None = _LONG_AGO, created: int = _LONG_AGO, status: str = "running"
) -> tuple:
    """Run the guard on one job; its status and reason afterwards, and whether the guard refused."""
    with real_modules_swapped():
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")  # canonical: ignore py-adhoc-db-engine (test)
    try:
        async with engine.begin() as connection:
            tables = [_models.FleetSyncJob.__table__, _models.FleetSyncNodeState.__table__]
            await connection.run_sync(_models.Base.metadata.create_all, tables=tables)
        async with AsyncSession(engine) as db:  # canonical: ignore py-adhoc-db-engine (test-local)
            db.add(_models.FleetSyncJob(job_id="j1", strategy="rolling", status=status, created_at=_before(created)))
            db.add(
                _models.FleetSyncNodeState(
                    job_id="j1", node_id="n1", status="syncing", started_at=_before(node_started)
                )
            )
            await db.commit()
            try:
                await _guard.assert_no_running_sync(db, tasks)
                refused = False
            except HTTPException as error:
                refused = error.status_code == 409
            await db.commit()
            job = (await db.execute(select(_models.FleetSyncJob))).scalar_one()
            return refused, job.status, job.failure_reason
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_a_job_with_no_task_and_no_progress_is_failed_and_the_next_one_starts() -> None:
    refused, status, reason = await _check({})
    assert (refused, status) == (False, "failed")
    assert "no progress" in reason


@pytest.mark.asyncio
async def test_a_task_that_ended_without_writing_its_result_counts_as_gone() -> None:
    ended = asyncio.create_task(asyncio.sleep(0))
    await ended
    refused, status, _ = await _check({"j1": ended})
    assert (refused, status) == (False, "failed")


@pytest.mark.asyncio
async def test_a_silent_job_whose_task_still_lives_is_left_alone() -> None:
    """The dangerous direction: one node may take longer than the silence limit."""
    working = asyncio.create_task(asyncio.Event().wait())
    try:
        assert await _check({"j1": working}) == (True, "running", None)
    finally:
        working.cancel()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("node_started", "created"), [(_JUST_NOW, _LONG_AGO), (None, _JUST_NOW)], ids=["node-stamp", "just-created"]
)
async def test_recent_progress_keeps_the_job(node_started, created) -> None:
    """Judged on progress, not on age."""
    assert await _check({}, node_started, created) == (True, "running", None)


@pytest.mark.asyncio
async def test_a_queued_job_counts_as_soon_as_its_task_lives() -> None:
    """Between queueing a job and its first step it says "pending"; a second request must not slip in there."""
    working = asyncio.create_task(asyncio.Event().wait())
    try:
        assert await _check({"j1": working}, status="pending") == (True, "pending", None)
    finally:
        working.cancel()


@pytest.mark.asyncio
async def test_a_job_that_waits_for_a_person_blocks_nothing_and_stays() -> None:
    """The strategy "manual" queues a job and starts nothing."""
    assert await _check({}, status="pending") == (False, "pending", None)


@pytest.mark.parametrize("rel", ["api/code_sync.py", "services/schedule_executor.py"])
def test_every_fleet_sync_is_started_through_the_function_that_registers_it(rel) -> None:
    """The scheduled run used to await the job directly: silent on one slow node, it would have counted as dead."""
    tree = ast.parse((SLM_ROOT / rel).read_text(encoding="utf-8"))
    starters = {
        function.name
        for function in ast.walk(tree)
        if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef))
        for call in ast.walk(function)
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == "_run_fleet_sync_job"
    }
    assert starters == ({"start_fleet_sync_job"} if rel == "api/code_sync.py" else set())
