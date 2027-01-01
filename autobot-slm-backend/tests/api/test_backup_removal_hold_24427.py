# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A backup that is being removed is held until its file and row are gone, and no file call blocks (#24427).

Real files, real rows and the real routes; a file call or a commit is stopped half way to see what others are told.
"""

from __future__ import annotations

import asyncio
import importlib
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi import HTTPException

from autobot_shared.eventually import eventually
from services import backup_jobs

sys.path.insert(0, str(Path(__file__).resolve().parent))
_real_orm = importlib.import_module("_real_orm_import")
_SVC = _real_orm.SLM_ROOT / "services"
_, _, backup_service, _, stateful = _real_orm.import_modules_with_real_orm(
    ("api.stateful",),
    path_loaded={
        "services.service_restart": _SVC / "service_restart.py",
        "services.redis_restore": _SVC / "redis_restore.py",
        "services.backup": _SVC / "backup.py",
        "services.restore_record": _SVC / "restore_record.py",  # the restore route records what it starts
    },
)
_models = _real_orm.REAL_MODULES["models.database"]
Backup = _models.Backup

with _real_orm.real_modules_swapped():
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


@pytest.fixture
async def sessions(tmp_path):
    """Sessions on one real database, so that two requests do not share a session."""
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

    try:
        yield _open
    finally:
        for session in opened:
            await session.close()
        await engine.dispose()


@pytest.fixture(autouse=True)
def storage(tmp_path, monkeypatch) -> Path:
    directory = tmp_path / "storage"
    directory.mkdir()
    monkeypatch.setattr(backup_service, "BACKUP_STORAGE_DIR", directory)
    monkeypatch.setitem(sys.modules, "services.backup", backup_service)  # the routes import it when they run
    monkeypatch.setattr(backup_jobs, "_held", set())

    def _never_run(coro, **_):
        coro.close()
        return asyncio.get_running_loop().create_future()  # a task that has not ended: its holds stay

    monkeypatch.setattr(stateful, "fire_and_forget", _never_run)
    return directory


class _Gate:
    """Stops whoever comes until ``release`` is set; ``reached`` says that someone did."""

    def __init__(self):
        self.reached, self.release = threading.Event(), threading.Event()
        self.thread = None

    def wait_in_thread(self):
        self.thread = threading.get_ident()
        self.reached.set()
        self.release.wait(30)

    async def wait_in_loop(self):
        self.reached.set()
        await eventually(self.release.is_set)


@pytest.fixture
def gate():
    held = _Gate()
    yield held
    held.release.set()


def _stop_unlink(monkeypatch, gate: _Gate, target: Path) -> None:
    real = Path.unlink

    def _unlink(self, missing_ok=False):
        if self == target:
            gate.wait_in_thread()
        real(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", _unlink)


async def _stored(db, directory: Path, backup_id: str, age_hours: int = 0) -> Path:
    """A completed Redis backup: its file in storage and its row."""
    path = directory / f"{backup_id}_20260101_000000.rdb"
    await asyncio.to_thread(path.write_bytes, b"REDIS")
    created = datetime.now(timezone.utc) - timedelta(hours=age_hours)
    db.add(
        Backup(
            backup_id=backup_id,
            node_id="n1",
            service_type="redis",
            status="completed",
            backup_path=str(path),
            created_at=created,
        )
    )
    await db.commit()
    return path


async def _ids(db) -> set:
    return set((await db.execute(select(Backup.backup_id))).scalars().all())


def _service():
    return backup_service.BackupService.__new__(backup_service.BackupService)


async def _restore_route(db, backup_id: str):
    return await stateful.restore_backup(backup_id=backup_id, db=db, _={})


async def test_a_restore_asked_for_while_the_backup_is_deleted_is_told_so(sessions, storage, gate, monkeypatch):
    path = await _stored(sessions(), storage, "bk1")
    _stop_unlink(monkeypatch, gate, path)
    delete = asyncio.create_task(_service().delete_backup(sessions(), "bk1"))
    await eventually(gate.reached.is_set, watch=delete)

    with pytest.raises(HTTPException) as exc:
        await _restore_route(sessions(), "bk1")
    ok, message = await _service().delete_backup(sessions(), "bk1")

    assert (exc.value.status_code, exc.value.detail) == (409, "The backup is being deleted")
    assert not backup_jobs.start_restore("bk1", "n1", asyncio.Event().wait, pytest.fail, "job")
    assert (ok, message) == (False, "Backup is already being deleted")
    gate.release.set()
    assert (await delete)[0] and not path.exists() and await _ids(sessions()) == set()
    assert not backup_jobs.removal_running("bk1")


async def test_a_delete_can_not_pass_between_what_a_restore_saw_and_its_start(sessions, storage, gate, monkeypatch):
    path = await _stored(sessions(), storage, "bk1")

    async def _look(_backup):
        await gate.wait_in_loop()

    monkeypatch.setattr(stateful, "missing_file_reason", _look)
    restore = asyncio.create_task(_restore_route(sessions(), "bk1"))
    await eventually(gate.reached.is_set, watch=restore)

    with pytest.raises(HTTPException) as exc:
        await stateful.delete_backup(backup_id="bk1", db=sessions(), _={})
    gate.release.set()
    answer = await restore

    assert (exc.value.status_code, exc.value.detail) == (409, "Backup is being restored")
    assert answer.success and path.exists()
    assert backup_jobs.restore_running("bk1")


async def test_a_refused_restore_leaves_the_backup_free(sessions):
    with pytest.raises(HTTPException):
        await _restore_route(sessions(), "unknown")

    with backup_jobs.removing("unknown") as held:
        assert held


async def test_a_commit_that_fails_releases_the_backup_which_can_be_deleted_again(sessions, storage, monkeypatch):
    path = await _stored(sessions(), storage, "bk1")
    db, held_at_commit = sessions(), []

    async def _fails():
        held_at_commit.append(backup_jobs.removal_running("bk1"))
        raise OSError("database is gone")

    monkeypatch.setattr(db, "commit", _fails)

    with pytest.raises(OSError):
        await _service().delete_backup(db, "bk1")

    assert held_at_commit == [True] and not backup_jobs.removal_running("bk1")
    await db.rollback()
    assert not path.exists() and await _ids(sessions()) == {"bk1"}
    assert (await _service().delete_backup(sessions(), "bk1"))[0]


async def test_a_cancelled_delete_holds_the_backup_until_its_file_is_removed(sessions, storage, gate, monkeypatch):
    path = await _stored(sessions(), storage, "bk1")
    _stop_unlink(monkeypatch, gate, path)
    delete = asyncio.create_task(_service().delete_backup(sessions(), "bk1"))
    await eventually(gate.reached.is_set, watch=delete)

    delete.cancel()
    for _ in range(5):
        await asyncio.sleep(0)

    assert not delete.done() and backup_jobs.removal_running("bk1")
    gate.release.set()
    with pytest.raises(asyncio.CancelledError):
        await delete
    assert not path.exists() and not backup_jobs.removal_running("bk1")


async def test_retention_holds_each_backup_until_its_row_is_gone(sessions, storage, gate, monkeypatch):
    await _stored(sessions(), storage, "new")
    await _stored(sessions(), storage, "old", age_hours=1)
    db = sessions()
    real_commit = db.commit

    async def _stopped_commit():
        await gate.wait_in_loop()
        await real_commit()

    monkeypatch.setattr(db, "commit", _stopped_commit)
    prune = asyncio.create_task(_service().apply_retention(db, "n1", "redis", keep_count=1, max_age_days=0))
    await eventually(gate.reached.is_set, watch=prune)

    with pytest.raises(HTTPException) as exc:
        await _restore_route(sessions(), "old")
    gate.release.set()

    assert exc.value.detail == "The backup is being deleted"
    assert await prune == ["old"]
    assert not backup_jobs.removal_running("old")


async def test_retention_skips_a_backup_that_someone_else_is_removing(sessions, storage):
    await _stored(sessions(), storage, "new")
    taken = await _stored(sessions(), storage, "taken", age_hours=1)
    free = await _stored(sessions(), storage, "free", age_hours=2)

    with backup_jobs.removing("taken"):
        removed = await _service().apply_retention(sessions(), "n1", "redis", keep_count=1, max_age_days=0)

    assert removed == ["free"] and taken.exists() and not free.exists()
    assert await _ids(sessions()) == {"new", "taken"}


async def test_a_commit_that_fails_in_retention_leaves_the_other_backups_whole(sessions, storage, monkeypatch):
    await _stored(sessions(), storage, "new")
    second = await _stored(sessions(), storage, "second", age_hours=1)
    third = await _stored(sessions(), storage, "third", age_hours=2)
    db = sessions()

    async def _fails():
        raise OSError("database is gone")

    monkeypatch.setattr(db, "commit", _fails)

    with pytest.raises(OSError):
        await _service().apply_retention(db, "n1", "redis", keep_count=1, max_age_days=0)

    assert not second.exists() and third.exists()
    assert not backup_jobs.removal_running("second") and not backup_jobs.removal_running("third")


async def test_retention_does_not_report_a_backup_deleted_since_it_was_listed(sessions, storage, monkeypatch):
    await _stored(sessions(), storage, "new")
    await _stored(sessions(), storage, "old", age_hours=1)
    service = _service()
    listed = service._stored_here

    def _list_then_delete(recorded):
        answer = listed(recorded)
        asyncio.run_coroutine_threadsafe(_service().delete_backup(sessions(), "old"), loop).result(30)
        return answer

    loop = asyncio.get_running_loop()
    monkeypatch.setattr(service, "_stored_here", _list_then_delete)

    assert await service.apply_retention(sessions(), "n1", "redis", keep_count=1, max_age_days=0) == []


@pytest.mark.parametrize("during_look", [1, 2], ids=["after-the-listing", "during-the-last-look"])
async def test_retention_keeps_a_backup_when_the_newer_one_is_deleted_meanwhile(
    sessions, storage, monkeypatch, during_look
):
    await _stored(sessions(), storage, "new")
    old = await _stored(sessions(), storage, "old", age_hours=1)
    service, loop, looks = _service(), asyncio.get_running_loop(), []
    look = service._stored_here

    def _look_then_delete(recorded):
        answer = look(recorded)
        looks.append(recorded)
        if len(looks) == during_look:
            asyncio.run_coroutine_threadsafe(_service().delete_backup(sessions(), "new"), loop).result(30)
        return answer

    monkeypatch.setattr(service, "_stored_here", _look_then_delete)

    removed = await service.apply_retention(sessions(), "n1", "redis", keep_count=1, max_age_days=0)

    assert removed == [] and old.exists() and await _ids(sessions()) == {"old"}


async def test_a_newer_backup_in_removal_counts_for_the_count_rule_and_not_for_the_age_rule(sessions, storage):
    await _stored(sessions(), storage, "new")
    old = await _stored(sessions(), storage, "old", age_hours=48)

    with backup_jobs.removing("new"):
        by_count = await _service().apply_retention(sessions(), "n1", "redis", keep_count=1, max_age_days=0)
        kept = old.exists()
        by_age = await _service().apply_retention(sessions(), "n1", "redis", keep_count=1, max_age_days=1)

    assert by_count == [] and kept
    assert by_age == ["old"] and not old.exists()


async def test_files_are_removed_and_the_directory_is_made_outside_the_event_loop(sessions, storage, monkeypatch):
    path = await _stored(sessions(), storage, "bk1")
    threads = {}
    real_unlink, real_mkdir = Path.unlink, Path.mkdir

    def _unlink(self, missing_ok=False):
        if self == path:
            threads["unlink"] = threading.get_ident()
        real_unlink(self, missing_ok=missing_ok)

    def _mkdir(self, *args, **kwargs):
        if self == storage:
            threads["mkdir"] = threading.get_ident()
        real_mkdir(self, *args, **kwargs)

    async def _scp(*_, **__):
        return True, ""

    monkeypatch.setattr(Path, "unlink", _unlink)
    monkeypatch.setattr(Path, "mkdir", _mkdir)
    service = backup_service.BackupService()
    assert threads == {}, "making the service touches no disk: it can happen in a request, at the first import"
    monkeypatch.setattr(service, "_run_command", _scp)

    await service._copy_backup_to_storage("192.0.2.10", "autobot", 22, "/var/lib/redis/dump.rdb", "bk2")
    await service.delete_backup(sessions(), "bk1")

    assert set(threads) == {"unlink", "mkdir"}
    assert threading.get_ident() not in threads.values()
