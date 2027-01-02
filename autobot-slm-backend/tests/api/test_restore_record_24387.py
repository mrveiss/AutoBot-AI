# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How a restore ended is stored where the Backups page reads it, also after a restart of the server (#24387).

The route, its job and the restore itself are the real ones, on a real database; the node is played by
``_redis_restore_node.py``.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import importlib
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from autobot_shared.eventually import eventually
from services import backup_jobs, redis_save
from services.background_tasks import cancel_and_wait
from services.startup_reconcile import startup_reconcile

sys.path.insert(0, str(Path(__file__).resolve().parent))
_real_orm = importlib.import_module("_real_orm_import")
_played = importlib.import_module("_redis_restore_node")

_SVC = _real_orm.SLM_ROOT / "services"
_, redis_restore, backup_service, restore_record, stateful, errors = _real_orm.import_modules_with_real_orm(
    ("api.stateful", "api.errors"),
    path_loaded={
        "services.service_restart": _SVC / "service_restart.py",
        "services.redis_restore": _SVC / "redis_restore.py",
        "services.backup": _SVC / "backup.py",
        "services.restore_record": _SVC / "restore_record.py",
    },
)
_models = _real_orm.REAL_MODULES["models.database"]

with _real_orm.real_modules_swapped():
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

SAVED = b"REDIS rows of the backup"


@pytest.fixture
async def sessions(tmp_path, monkeypatch):
    """Sessions on one real database, which ``services.database`` hands out to the job as well."""
    with _real_orm.real_modules_swapped():
        url = f"sqlite+aiosqlite:///{tmp_path / 'slm.db'}"
        engine = create_async_engine(url)  # canonical: ignore py-adhoc-db-engine
        async with engine.begin() as conn:
            await conn.run_sync(_models.Base.metadata.create_all)
    make = async_sessionmaker(engine, expire_on_commit=False)  # canonical: ignore py-adhoc-db-engine
    opened = []

    def _open():
        opened.append(make())
        return opened[-1]

    @contextlib.asynccontextmanager
    async def _scope():
        async with make() as session:
            yield session

    database = SimpleNamespace(db_service=SimpleNamespace(session=_scope))
    monkeypatch.setitem(sys.modules, "services.database", database)
    monkeypatch.setitem(sys.modules, "services.backup", backup_service)
    monkeypatch.setitem(sys.modules, "services.restore_record", restore_record)
    monkeypatch.setitem(sys.modules, "api.code_sync", None)  # its import fails: that must not skip the restores
    monkeypatch.setattr(backup_jobs, "_held", set())
    try:
        yield _open
    finally:
        for session in opened:
            await session.close()
        await engine.dispose()


@pytest.fixture
def node(tmp_path, monkeypatch):
    fake = _played.RedisNode(tmp_path)
    monkeypatch.setattr(redis_restore, "run_command", fake.run)
    monkeypatch.setattr(redis_restore, "systemctl_redis", fake.systemctl)
    monkeypatch.setattr(redis_restore, "_UPLOAD_PARENT", str(tmp_path))
    monkeypatch.setattr(redis_restore, "RESTORE_STEP_TIMEOUT_S", 0)
    monkeypatch.setattr(redis_restore, "_RECOVERY_PAUSE_S", 0)
    monkeypatch.setattr(redis_save, "_POLL_S", 0)
    return fake


@pytest.fixture
async def stored(sessions, tmp_path, monkeypatch) -> Path:
    """A completed Redis backup of a registered node: its file in storage and its row."""
    storage = tmp_path / "storage"
    await asyncio.to_thread(storage.mkdir)
    monkeypatch.setattr(backup_service, "BACKUP_STORAGE_DIR", storage)
    path = storage / "bk1.rdb"
    await asyncio.to_thread(path.write_bytes, SAVED)
    db = sessions()
    db.add(_models.Node(node_id="n1", hostname="redis-node", ip_address="192.0.2.10"))
    db.add(
        _models.Backup(
            backup_id="bk1",
            node_id="n1",
            service_type="redis",
            status="completed",
            backup_path=str(path),
            checksum=hashlib.sha256(SAVED).hexdigest(),
        )
    )
    await db.commit()
    return path


async def _start_restore(sessions) -> str:
    return (await stateful.restore_backup(backup_id="bk1", db=sessions(), _={})).job_id


async def _restores(sessions) -> list:
    """What the page gets, read in a new session: as after a reload."""
    return (await stateful.get_restores(db=sessions(), _={}, limit=20)).restores


async def _ended() -> None:
    await eventually(lambda: not backup_jobs.restore_running("bk1"))


async def test_a_running_restore_is_listed_with_its_backup_and_node(sessions, node, stored):
    node.hang_next_start = True
    job_id = await _start_restore(sessions)
    await eventually(lambda: node.hanging)

    [record] = await _restores(sessions)

    assert (record.job_id, record.backup_id, record.node_id, record.state) == (job_id, "bk1", "n1", "running")
    assert record.started_at and record.ended_at is None
    await cancel_and_wait(*backup_jobs.running_restores())


async def test_a_restore_that_worked_is_listed_as_succeeded_with_its_message(sessions, node, stored):
    await _start_restore(sessions)
    await _ended()

    [record] = await _restores(sessions)

    assert (record.state, node.memory) == ("succeeded", SAVED)
    assert record.message.startswith("Restore completed") and record.ended_at


async def test_a_refused_restore_is_listed_as_failed_with_the_reason(sessions, node, stored):
    node.can_save = False
    await _start_restore(sessions)
    await _ended()

    [record] = await _restores(sessions)

    assert record.state == "failed"
    assert "Redis was not stopped" in record.message and "stop" not in node.calls


async def test_a_restore_that_failed_after_the_stop_says_which_data_redis_runs_on(sessions, node, stored):
    node.swap = "lost"
    await _start_restore(sessions)
    await _ended()

    [record] = await _restores(sessions)

    assert record.state == "failed" and "stop" in node.calls
    assert "Redis runs on the data it had before" in record.message


async def test_a_restore_the_shutdown_stops_is_interrupted_and_keeps_what_was_done(sessions, node, stored):
    node.hang_next_start = True
    await _start_restore(sessions)
    await eventually(lambda: node.hanging)

    await cancel_and_wait(*backup_jobs.running_restores())
    [record] = await _restores(sessions)

    assert record.state == "interrupted" and record.ended_at
    assert "Redis runs on the data it had before" in record.message


async def test_a_restore_stopped_after_its_data_was_verified_is_listed_as_succeeded(
    sessions, node, stored, monkeypatch
):
    done = AsyncMock(side_effect=backup_jobs.RestoreDone("Redis runs on the restored data"))
    monkeypatch.setattr(backup_service.backup_service, "execute_restore", done)

    await _start_restore(sessions)
    await _ended()
    [record] = await _restores(sessions)

    assert (record.state, record.message) == ("succeeded", "Redis runs on the restored data")


async def _left_running(sessions, job_id: str = "lost") -> None:
    """The record of a restore whose process is gone."""
    await restore_record._open_record(sessions(), job_id, "bk1", "n1")


async def test_after_a_restart_a_restore_without_a_job_is_interrupted(sessions):
    await _left_running(sessions)

    with _real_orm.real_modules_swapped():
        await startup_reconcile()
    row = (await sessions().execute(select(_models.NodeEvent))).scalar_one()

    assert row.details["state"] == "interrupted" and row.details["ended_at"]
    assert "restarted while this restore was running" in row.message


async def test_a_restore_that_has_a_job_is_left_running(sessions, node, stored):
    node.hang_next_start = True
    await _start_restore(sessions)
    await eventually(lambda: node.hanging)

    marked = await restore_record.mark_restores_interrupted(sessions())

    assert marked == 0 and [r.state for r in await _restores(sessions)] == ["running"]
    await cancel_and_wait(*backup_jobs.running_restores())


async def test_a_running_record_without_a_job_is_not_shown_as_running(sessions):
    """The end of a restore may fail to be written; nothing must then look as if it still ran."""
    await _left_running(sessions)

    [record] = await _restores(sessions)

    assert record.state == "interrupted" and "could not be recorded" in record.message


async def test_the_records_own_sentences_carry_a_code_and_what_a_restore_says_carries_none(sessions, monkeypatch):
    await _left_running(sessions, "unrecorded")
    await _left_running(sessions, "restarted")
    [_, first] = await _restores(sessions)
    assert (first.job_id, first.code) == ("unrecorded", "unrecorded")

    with _real_orm.real_modules_swapped():
        await startup_reconcile()
    assert {record.code for record in await _restores(sessions)} == {"restarted"}

    await restore_record._record_end("restarted", "failed", "Failed to move backup file: no space")
    assert (await _restores(sessions))[0].code is None


async def test_a_record_without_a_code_is_listed_with_its_message(sessions):
    db = sessions()
    older = {"backup_id": "bk1", "state": "failed", "ended_at": None}
    db.add(
        _models.NodeEvent(
            event_id="restore-older", node_id="n1", event_type="backup_restore", message="as stored", details=older
        )
    )
    await db.commit()

    [record] = await _restores(sessions)

    assert (record.message, record.code) == ("as stored", None)


async def test_a_restore_that_can_not_be_recorded_does_not_run(sessions, node, stored, monkeypatch):
    async def _no_database(*_):
        raise OSError("database is not there")

    monkeypatch.setattr(restore_record, "_open_record", _no_database)

    with pytest.raises(OSError):
        await _start_restore(sessions)
    await _ended()

    assert node.calls == [] and await _restores(sessions) == []


async def test_an_event_an_agent_synced_is_not_taken_for_a_restore(sessions):
    db = sessions()
    forged = {"backup_id": "bk1", "state": "succeeded", "ended_at": None}
    db.add(
        _models.NodeEvent(
            event_id="0123abcd-4567-89", node_id="n1", event_type="backup_restore", message="x", details=forged
        )
    )
    await db.commit()

    assert await _restores(sessions) == []


async def test_a_second_restore_of_a_backup_does_not_make_the_first_look_as_if_it_ran(sessions, node, stored):
    await _left_running(sessions, "first")
    node.hang_next_start = True
    second = await _start_restore(sessions)
    await eventually(lambda: node.hanging)

    states = {r.job_id: r.state for r in await _restores(sessions)}

    assert states == {second: "running", "first": "interrupted"}
    await cancel_and_wait(*backup_jobs.running_restores())


@pytest.mark.parametrize("leaving", [OSError("connection lost"), asyncio.CancelledError()], ids=["error", "cancel"])
async def test_the_result_is_kept_when_leaving_the_restores_session_fails(sessions, node, stored, monkeypatch, leaving):
    database = sys.modules["services.database"].db_service
    real, entered = database.session, []

    @contextlib.asynccontextmanager
    async def _session():
        entered.append(None)
        first = len(entered) == 1  # the restore's own; the record of its end has the next one
        async with real() as session:
            yield session
        if first:
            raise leaving

    monkeypatch.setattr(database, "session", _session)
    await _start_restore(sessions)
    await _ended()

    [record] = await _restores(sessions)

    assert record.state == "succeeded" and record.message.startswith("Restore completed")


async def test_clearing_by_severity_leaves_the_restores(sessions):
    await _left_running(sessions)
    db = sessions()
    db.add(_models.NodeEvent(event_id="other", node_id="n1", event_type="state_change", severity="info", message="x"))
    await db.commit()

    cleared = await errors.clear_errors(db=sessions(), user={}, severity="info", older_than_hours=None)
    left = (await sessions().execute(select(_models.NodeEvent.event_id))).scalars().all()

    assert (cleared.deleted_count, left) == (1, ["restore-lost"])
