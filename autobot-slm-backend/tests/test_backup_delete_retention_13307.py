# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Backups must be deletable, prunable, and land somewhere findable (#13307).

The Backups page could create a backup and nothing else. `@router.delete` count
in `api/stateful.py` was **0**, so nothing in the system could reclaim space —
retention was not a missing convenience, it was unimplementable. And the
destination was the service account's home directory, chosen by a fallback
rather than a decision: `config.py` said `~/slm-backups` while
`services/backup.py` named `/var/lib/slm/backups` in a branch that could never
run, because `settings` has always defined `backup_dir`.

Two of these tests guard against destroying data rather than merely failing:

* deleting a backup whose copy-to-storage failed must NOT unlink the path it
  recorded — that is the live `/var/lib/redis/dump.rdb` on the target node;
* a run of failed backups must not let retention evict the last good one.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from services import backup_jobs
from services.background_tasks import cancel_and_wait
from testkit.fake_async_session import FakeAsyncSession

pytestmark = pytest.mark.asyncio


class _FakeBackup:
    def __init__(self, backup_id, status="completed", path=None, created=None, node="n1", svc="redis"):
        self.backup_id = backup_id
        self.status = status
        self.backup_path = path
        self.created_at = created or datetime.now(timezone.utc)
        self.node_id = node
        self.service_type = svc


def _fake_db(rows) -> FakeAsyncSession:
    """Enough AsyncSession for the delete/retention paths: every query answers *rows*."""
    return FakeAsyncSession(default_result=list(rows))


def _real_backup_module():
    """Load services/backup.py for real, bypassing the harness stub.

    The slm-backend conftest hands out MagicMocks for `config` and much of
    `services`. Asserting against those is vacuous — every attribute is a truthy
    mock, so a test can pass whether or not the code does anything. Loading the
    module from its own path is the only way these tests measure the real thing.
    """
    import importlib.util
    import sys

    root = Path(__file__).resolve().parents[1]
    for extra in (str(root), str(root.parent)):
        if extra not in sys.path:
            sys.path.insert(0, extra)

    spec = importlib.util.spec_from_file_location("_real_slm_backup_13307", root / "services" / "backup.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def backup_module():
    try:
        return _real_backup_module()
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"services/backup.py not importable in this environment: {exc}")


@pytest.fixture()
def service(backup_module, tmp_path, monkeypatch):
    """A BackupService writing into a tmp dir instead of /var/lib/slm/backups."""
    monkeypatch.setattr(backup_module, "BACKUP_STORAGE_DIR", tmp_path)
    return backup_module.BackupService.__new__(backup_module.BackupService)


# --- destination -----------------------------------------------------------


def _code_lines(path: Path) -> str:
    """Source with comment-only lines dropped.

    The comments explaining this change quote the old values verbatim, so a
    naive substring check matches its own rationale and fails forever.
    """
    return "\n".join(
        line for line in path.read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("#")
    )


def test_storage_dir_is_not_a_home_directory():
    """The reported symptom: 'no idea where they are created'.

    Asserted against config.py's source rather than `settings`, which the
    harness replaces with a MagicMock whose every attribute is truthy.
    """
    config_src = _code_lines(Path(__file__).resolve().parents[1] / "config.py")

    assert (
        'Path.home() / "slm-backups"' not in config_src
    ), "backup_dir still defaults to the service account's home directory"
    assert 'os.getenv("SLM_BACKUP_DIR", "/var/lib/slm/backups")' in config_src


def test_service_and_config_agree_on_one_destination(backup_module):
    """The two files used to name different defaults, the dead one being right."""
    backup_src = _code_lines(Path(__file__).resolve().parents[1] / "services" / "backup.py")

    assert 'hasattr(settings, "backup_dir")' not in backup_src, (
        "the dead hasattr fallback is back — it named a different default that "
        "could never apply, which is how the two files disagreed"
    )
    assert "require_path_string(settings.backup_dir" in backup_src, (
        "services/backup.py must take the destination from settings.backup_dir "
        "alone, validated at the boundary (#14217) — a second literal here is "
        "exactly how the two files came to disagree"
    )


def test_storage_dir_is_a_real_path_even_when_settings_is_mocked(backup_module):
    """#14217: settings is a MagicMock in this harness — BACKUP_STORAGE_DIR must
    still be a real, safe Path, not a directory tree grown from a mock's repr.

    Before the fix, `Path(settings.backup_dir)` never raised for the mocked
    attribute (a MagicMock's default `__fspath__` embeds "/" separators), so
    it silently became a multi-component path built from the mock's own
    name/id — exactly the `MagicMock/mock.settings.backup_dir/<id>/` tree
    reported in #14217. It must now fall back to a real, hardcoded location
    instead of that mock-derived path.
    """
    resolved = backup_module.BACKUP_STORAGE_DIR

    assert isinstance(resolved, Path)
    assert "MagicMock" not in str(resolved), f"BACKUP_STORAGE_DIR still carries the mock's repr: {resolved}"
    assert resolved == backup_module._FALLBACK_BACKUP_DIR


def test_import_survives_an_unwritable_destination(backup_module):
    """The destination moved to a root-owned path; import must not die on it.

    `backup_service` is constructed at module import. An unguarded mkdir there
    raises PermissionError on any host where the ansible role has not run yet —
    and in CI — taking the whole API down. Found by running it.
    """
    assert backup_module.backup_service is not None
    assert backup_module.BackupService._ensure_storage_dir() in (True, False)


# --- delete ----------------------------------------------------------------


async def test_delete_removes_the_record_and_the_file(service, tmp_path):
    stored = tmp_path / "abc_20260804.rdb"
    await asyncio.to_thread(stored.write_bytes, b"rdb")
    db = _fake_db([_FakeBackup("abc", path=str(stored))])

    ok, message = await service.delete_backup(db, "abc")

    assert ok, message
    assert not stored.exists(), "the stored file must go with the record"
    assert db.deleted and db.commits == 1


async def test_delete_succeeds_when_the_file_is_already_gone(service, tmp_path):
    """A row pointing at a missing file is what a half-finished cleanup leaves.

    Refusing to delete it would make that state unrecoverable through the API —
    which is the situation this issue is about.
    """
    db = _fake_db([_FakeBackup("abc", path=str(tmp_path / "vanished.rdb"))])

    ok, _ = await service.delete_backup(db, "abc")

    assert ok
    assert db.deleted


async def test_delete_never_unlinks_a_path_outside_the_backup_store(service, tmp_path):
    """The dangerous case, and the reason `_unlink_backup_file` is scoped.

    An entry from before #24375 holds the REMOTE path when the copy to SLM storage
    failed — for Redis that is the live `/var/lib/redis/dump.rdb` on the target
    node. Unlinking it would destroy the data the backup exists to protect.
    """
    outside = tmp_path.parent / "live-dump.rdb"
    await asyncio.to_thread(outside.write_bytes, b"production data")
    db = _fake_db([_FakeBackup("abc", path=str(outside))])

    ok, _ = await service.delete_backup(db, "abc")

    assert ok, "the record must still be removable"
    assert outside.exists(), (
        "delete_backup unlinked a file outside the backup store — for a "
        "copy-failed backup that path is the live database on the target node"
    )


async def test_delete_removes_the_servers_own_file_from_an_earlier_storage_directory(service, tmp_path):
    """The directory has changed since; the name, which begins with the backup's id, tells whose file it is."""
    earlier = tmp_path.parent / "abc_20260101_000000.rdb"
    await asyncio.to_thread(earlier.write_bytes, b"rdb")
    db = _fake_db([_FakeBackup("abc", path=str(earlier))])

    ok, message = await service.delete_backup(db, "abc")

    assert ok, message
    assert not earlier.exists() and db.deleted


async def test_an_in_progress_backup_is_not_deletable(service, backup_module):
    # The module's own enum, not a literal: models.database is stubbed in this
    # harness, so a hardcoded "in_progress" would never match its .value.
    in_progress = backup_module.BackupStatus.IN_PROGRESS.value
    db = _fake_db([_FakeBackup("abc", status=in_progress)])

    ok, message = await service.delete_backup(db, "abc")

    assert not ok
    assert "in progress" in message.lower()
    assert not db.deleted


async def test_deleting_an_unknown_backup_reports_not_found(service):
    ok, message = await service.delete_backup(_fake_db([]), "nope")

    assert not ok
    assert message == "Backup not found"


# --- a pending backup and its job (#24267) ----------------------------------


async def _created_with_job(backup_module, backup_id, job):
    """Store a pending row the way create_backup does; return (db, row, the job's task)."""
    row = _FakeBackup(backup_id, status=backup_module.BackupStatus.PENDING.value)
    tasks = []

    def _start(coro, name):
        tasks.append(asyncio.create_task(coro, name=name))
        return tasks[-1]

    await backup_jobs.commit_and_start(_fake_db([row]), row, job, _start)
    return _fake_db([row]), row, tasks[0]


async def test_a_pending_backup_with_a_job_to_come_is_not_deletable(service, backup_module):
    release = asyncio.Event()
    db, _, task = await _created_with_job(backup_module, "held", release.wait)

    ok, message = await service.delete_backup(db, "held")

    assert not ok and message == "Backup is about to start"
    assert not db.deleted and db.commits == 0
    release.set()
    await task


async def test_a_pending_backup_no_job_holds_is_deletable(service, backup_module):
    """What a restart leaves: the row says pending and this process scheduled nothing for it."""
    db = _fake_db([_FakeBackup("orphan", status=backup_module.BackupStatus.PENDING.value)])

    ok, message = await service.delete_backup(db, "orphan")

    assert ok, message
    assert db.deleted


async def test_a_job_that_ends_without_starting_the_backup_releases_it(service, backup_module):
    async def _lost():
        raise RuntimeError("lost before it started")

    db, _, task = await _created_with_job(backup_module, "lost", _lost)
    await asyncio.gather(task, return_exceptions=True)

    ok, message = await service.delete_backup(db, "lost")

    assert ok, message


async def test_a_job_ending_while_the_row_is_read_does_not_let_a_stale_pending_through(
    service, backup_module, monkeypatch
):
    """Two things at once: the row read says pending, the job finishes before the delete acts on it."""
    release = asyncio.Event()
    db, _, task = await _created_with_job(backup_module, "racing", release.wait)
    read = db.execute

    async def _read_then_end_job(*args, **kwargs):
        result = await read(*args, **kwargs)
        release.set()
        await task
        return result

    monkeypatch.setattr(db, "execute", _read_then_end_job)

    ok, _ = await service.delete_backup(db, "racing")

    assert not ok and not db.deleted


async def test_a_row_that_could_not_be_stored_holds_nothing(backup_module, monkeypatch):
    db = _fake_db([])

    async def _refuse():
        raise OSError("database is gone")

    monkeypatch.setattr(db, "commit", _refuse)

    with pytest.raises(OSError):
        await backup_jobs.commit_and_start(db, _FakeBackup("unsaved"), asyncio.Event().wait, pytest.fail)

    assert not backup_jobs.may_still_start("unsaved")


# --- a backup that is being restored (#24367) -------------------------------


def _restoring(backup_id, node_id):
    """Start a restore the way the route does; return (the event that ends it, its task)."""
    release, tasks = asyncio.Event(), []

    def _start(coro, name):
        tasks.append(asyncio.create_task(coro, name=name))
        return tasks[-1]

    assert backup_jobs.start_restore(backup_id, node_id, release.wait, _start, f"job-{backup_id}")
    return release, tasks[0]


async def test_a_backup_being_restored_is_not_deletable_until_the_restore_ends(service, tmp_path):
    stored = tmp_path / "restoring.rdb"
    await asyncio.to_thread(stored.write_bytes, b"rdb")
    db = _fake_db([_FakeBackup("restoring", path=str(stored))])
    release, task = _restoring("restoring", "node-delete")

    ok, message = await service.delete_backup(db, "restoring")

    assert not ok and message == "Backup is being restored"
    assert stored.exists() and not db.deleted
    release.set()
    await task
    ok, message = await service.delete_backup(db, "restoring")
    assert ok, message


async def test_retention_leaves_a_backup_that_is_being_restored(service, tmp_path):
    now = datetime.now(timezone.utc)
    rows = [
        _FakeBackup(name, path=str(tmp_path / f"{name}.rdb"), created=now - timedelta(hours=hours))
        for hours, name in enumerate(("newest", "in-use", "oldest"))
    ]
    for row in rows:
        await asyncio.to_thread(Path(row.backup_path).write_bytes, b"x")
    release, task = _restoring("in-use", "node-retention")
    db = _fake_db(rows)

    removed = await service.apply_retention(db, "n1", "redis", keep_count=1, max_age_days=0)

    assert removed == ["oldest"], removed
    assert (tmp_path / "in-use.rdb").exists() and not (tmp_path / "oldest.rdb").exists()
    assert [row.backup_id for row in db.deleted] == ["oldest"]
    release.set()
    await task


async def test_a_second_restore_to_the_same_node_is_refused_and_one_to_another_node_is_not():
    release, task = _restoring("first", "node-busy")

    assert not backup_jobs.start_restore("second", "node-busy", release.wait, pytest.fail, "job-second")
    assert not backup_jobs.restore_running("second"), "a refused restore must hold nothing"
    other_release, other = _restoring("second", "node-free")

    release.set()
    other_release.set()
    await asyncio.gather(task, other)
    again_release, again = _restoring("second", "node-busy")
    again_release.set()
    await again


@pytest.mark.parametrize(("service_type", "refused"), [("redis", True), ("postgres", False)])
async def test_a_restore_is_refused_while_a_redis_backup_of_the_node_runs(service_type, refused):
    end, tasks = asyncio.Event(), []

    def _start(coro, name):
        tasks.append(asyncio.create_task(coro, name=name))
        return tasks[-1]

    row = _FakeBackup("overlap", status="pending", node="node-overlap", svc=service_type)
    await backup_jobs.commit_and_start(_fake_db([row]), row, end.wait, _start)

    started = backup_jobs.start_restore("earlier", "node-overlap", end.wait, _start, "job-overlap")

    assert started is not refused
    end.set()
    await asyncio.gather(*tasks)
    again, task = _restoring("earlier", "node-overlap")
    again.set()
    await task


async def test_the_shutdown_waits_until_a_running_restore_has_cleaned_up():
    """uvicorn ends the process without cancelling tasks: Redis stays off unless the shutdown does it."""
    started, ended = asyncio.Event(), []

    async def _restore():
        try:
            started.set()
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)
            ended.append("Redis runs again")

    backup_jobs.start_restore(
        "shut", "node-shut", _restore, lambda coro, name: asyncio.create_task(coro, name=name), "j"
    )
    await started.wait()

    await cancel_and_wait(*backup_jobs.running_restores())

    assert ended == ["Redis runs again"]
    assert backup_jobs.running_restores() == [] and not backup_jobs.restore_running("shut")


async def test_a_restore_that_fails_gives_its_backup_and_node_up():
    async def _fails():
        raise RuntimeError("no such node")

    backup_jobs.start_restore(
        "failing", "node-failing", _fails, lambda coro, name: asyncio.create_task(coro, name=name), "job-failing"
    )
    await asyncio.gather(*(task for task, _ in backup_jobs.running_restores()), return_exceptions=True)

    assert not backup_jobs.restore_running("failing")
    release, task = _restoring("failing", "node-failing")
    release.set()
    await task


async def test_a_task_cancelled_before_its_first_step_gives_up_what_it_held(service, backup_module):
    """#24267: such a task never runs a line of its job, so the job can't give anything up."""
    db, _, backup_task = await _created_with_job(backup_module, "unstarted", asyncio.Event().wait)
    _, restore_task = _restoring("unstarted-restore", "node-unstarted")

    backup_task.cancel()
    restore_task.cancel()
    await asyncio.gather(backup_task, restore_task, return_exceptions=True)

    ok, message = await service.delete_backup(db, "unstarted")
    assert ok, message
    assert not backup_jobs.restore_running("unstarted-restore")
    release, again = _restoring("another", "node-unstarted")
    release.set()
    await again


# --- retention -------------------------------------------------------------


async def test_old_entries_without_a_file_on_the_server_do_not_push_out_the_last_good_backup(service, tmp_path):
    """#24375: they say completed, but hold the path of the node's own data file, or of a file that is gone."""
    now = datetime.now(timezone.utc)
    good = _FakeBackup("good", path=str(tmp_path / "good.rdb"), created=now - timedelta(hours=3))
    await asyncio.to_thread(Path(good.backup_path).write_bytes, b"x")
    without_file = [
        _FakeBackup(f"gone{hours}", path=path, created=now - timedelta(hours=hours))
        for hours, path in enumerate(("/var/lib/redis/dump.rdb", str(tmp_path / "gone.rdb")), start=1)
    ]
    db = _fake_db([*without_file, good])

    removed = await service.apply_retention(db, "n1", "redis", keep_count=1, max_age_days=0)

    assert removed == [] and not db.deleted
    assert (tmp_path / "good.rdb").exists()


async def test_retention_leaves_files_in_an_earlier_storage_directory(service, tmp_path):
    """They were never pruned there: that they are found again must not remove them without anyone asking."""
    now = datetime.now(timezone.utc)
    rows = []
    for age, directory in enumerate((tmp_path, tmp_path.parent)):
        path = directory / f"kept{age}_20260101_000000.rdb"
        await asyncio.to_thread(path.write_bytes, b"x")
        rows.append(_FakeBackup(f"kept{age}", path=str(path), created=now - timedelta(days=age)))
    db = _fake_db(rows)

    assert await service.apply_retention(db, "n1", "redis", keep_count=1, max_age_days=0) == []
    assert not db.deleted and Path(rows[1].backup_path).exists()


async def test_retention_keeps_the_newest_n(service, tmp_path):
    now = datetime.now(timezone.utc)
    rows = []
    for i in range(5):
        path = tmp_path / f"b{i}.rdb"
        await asyncio.to_thread(path.write_bytes, b"x")
        rows.append(_FakeBackup(f"b{i}", path=str(path), created=now - timedelta(hours=i)))
    db = _fake_db(rows)

    removed = await service.apply_retention(db, "n1", "redis", keep_count=2, max_age_days=0)

    assert removed == ["b2", "b3", "b4"], removed
    assert (tmp_path / "b0.rdb").exists() and (tmp_path / "b1.rdb").exists()
    assert not (tmp_path / "b4.rdb").exists()


async def test_retention_prunes_by_age_independently_of_count(service, tmp_path):
    now = datetime.now(timezone.utc)
    fresh = _FakeBackup("fresh", path=str(tmp_path / "f.rdb"), created=now)
    old = _FakeBackup("old", path=str(tmp_path / "o.rdb"), created=now - timedelta(days=40))
    for b in (fresh, old):
        await asyncio.to_thread((tmp_path / f"{b.backup_id[0]}.rdb").write_bytes, b"x")
    db = _fake_db([fresh, old])

    removed = await service.apply_retention(db, "n1", "redis", keep_count=0, max_age_days=30)

    assert removed == ["old"], removed


async def test_retention_disabled_on_both_dimensions_removes_nothing(service, tmp_path):
    rows = [_FakeBackup(f"b{i}", path=str(tmp_path / f"b{i}.rdb")) for i in range(5)]
    db = _fake_db(rows)

    removed = await service.apply_retention(db, "n1", "redis", keep_count=0, max_age_days=0)

    assert removed == []
    assert db.commits == 0


async def test_a_naive_created_at_is_not_treated_as_ancient(service, tmp_path):
    """SQLite hands back naive datetimes; comparing them to an aware cutoff raises.

    Getting this wrong would either crash retention or silently prune everything.
    """
    naive_recent = datetime.now(timezone.utc).replace(tzinfo=None)
    db = _fake_db([_FakeBackup("b", path=str(tmp_path / "b.rdb"), created=naive_recent)])

    removed = await service.apply_retention(db, "n1", "redis", keep_count=0, max_age_days=30)

    assert removed == []


async def test_failed_backups_never_count_toward_the_keep_budget(backup_module):
    """The one moment retention matters is after a run of failures.

    If failed rows counted, three bad nights would evict the last good backup —
    precisely when it is the only thing standing between you and data loss.
    `apply_retention` only ever selects `completed` rows, so the fixture returns
    only those; this pins that the query stays that way.
    """
    import inspect

    source = inspect.getsource(backup_module.BackupService.apply_retention)
    assert "BackupStatus.COMPLETED.value" in source, (
        "apply_retention no longer filters to completed backups — a run of " "failures can now evict the last good one"
    )
