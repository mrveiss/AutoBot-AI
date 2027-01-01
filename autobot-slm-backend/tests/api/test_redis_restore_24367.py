# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A restore that fails leaves Redis running on the data it had (#24367).

What is asserted is what ends up in the files of the node and what the answer says; the node is played by
``_redis_restore_node.py``.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import importlib
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from autobot_shared.eventually import eventually
from services import redis_save
from testkit.fake_async_session import FakeAsyncSession

sys.path.insert(0, str(Path(__file__).resolve().parent))
_real_orm = importlib.import_module("_real_orm_import")
_played = importlib.import_module("_redis_restore_node")

_SVC = _real_orm.SLM_ROOT / "services"
service_restart, redis_restore, backup_service = _real_orm.import_modules_with_real_orm(
    (),
    path_loaded={
        "services.service_restart": _SVC / "service_restart.py",
        "services.redis_restore": _SVC / "redis_restore.py",
        "services.backup": _SVC / "backup.py",
    },
)
Backup = _real_orm.REAL_MODULES["models.database"].Backup

OLD, WRITTEN, RedisNode = _played.OLD, _played.WRITTEN, _played.RedisNode
NEWER = b"REDIS old rows and one that no save has seen"
SAVED = b"REDIS rows of the backup, rather more of them"
NODE = SimpleNamespace(ip_address="192.0.2.10", ssh_user="autobot", ssh_port=22)


@pytest.fixture()
def node(tmp_path, monkeypatch) -> RedisNode:
    fake = RedisNode(tmp_path)
    monkeypatch.setattr(redis_restore, "run_command", fake.run)
    monkeypatch.setattr(redis_restore, "systemctl_redis", fake.systemctl)
    monkeypatch.setattr(redis_restore, "_UPLOAD_PARENT", str(tmp_path))
    monkeypatch.setattr(redis_restore, "RESTORE_STEP_TIMEOUT_S", 0)  # one question, not five minutes of them
    monkeypatch.setattr(redis_restore, "_RECOVERY_PAUSE_S", 0)
    monkeypatch.setattr(redis_save, "_POLL_S", 0)
    return fake


@pytest.fixture()
def stored(tmp_path, monkeypatch) -> Path:
    """The backup's file in SLM storage."""
    storage = tmp_path / "storage"
    storage.mkdir()
    monkeypatch.setattr(backup_service, "BACKUP_STORAGE_DIR", storage)
    path = storage / "bk1.rdb"
    path.write_bytes(SAVED)
    return path


def _row(path: Path | str, **values):
    """A real ORM row, as a session hands it out: it has the table's columns and nothing else."""
    given = {"checksum": hashlib.sha256(SAVED).hexdigest(), **values}
    return Backup(
        backup_id="bk1", node_id="n1", service_type="redis", status="completed", backup_path=str(path), **given
    )


def _put(path: Path, content: bytes | None) -> None:
    """Write *content* to *path*, or remove it."""
    if content is None:
        path.unlink()
    else:
        path.write_bytes(content)


async def _restore(row):
    service = backup_service.BackupService.__new__(backup_service.BackupService)
    return await service.execute_restore(FakeAsyncSession(default_result=[row]), row.backup_id, NODE)


# --- a restore that works ----------------------------------------------------


async def test_redis_runs_on_the_backup_and_the_previous_data_is_kept_and_named(node, stored):
    ok, message = await _restore(_row(stored))

    assert ok, message
    assert node.memory == SAVED
    assert node.files() == {"data": SAVED, "before-restore": OLD}
    assert next(p.name for p in node.directory.glob("*.before-restore-*")) in message
    assert node.uploads() == []
    assert node.calls == ["copy", "save", "stop", "start"], "the copy must be made while Redis still runs"


@pytest.mark.parametrize("saves_when_it_stops", [True, False])
@pytest.mark.parametrize("present_file", [OLD, None])
async def test_the_data_kept_is_the_present_one_and_the_answer_says_as_of_when(
    node, stored, saves_when_it_stops, present_file
):
    """Without save rules Redis writes nothing when it stops: its file is then as old as its last save, or missing."""
    node.saves = saves_when_it_stops
    node.memory = NEWER
    _put(node.dump, present_file)

    ok, message = await _restore(_row(stored))

    assert ok and node.memory == SAVED, message
    assert node.files() == {"data": SAVED, "before-restore": NEWER}
    assert re.search(r"all of it up to \d{4}-\d\d-\d\d \d\d:\d\d:\d\d UTC; later changes only if", message)


async def test_a_backup_in_an_earlier_storage_directory_is_restored(node, stored, tmp_path):
    """The storage directory has changed (#13307, or its setting); the server's file is where it was."""
    earlier = tmp_path / "bk1_20260101_000000.rdb"
    _put(earlier, SAVED)

    ok, message = await _restore(_row(earlier))

    assert ok and node.memory == SAVED, message


async def test_a_backup_without_a_checksum_is_restored_and_the_answer_says_it_could_not_be_checked(node, stored):
    ok, message = await _restore(_row(stored, checksum=None))

    assert ok and node.memory == SAVED
    assert "no stored checksum" in message


# --- refused before the stop -------------------------------------------------


def _untouched(node: RedisNode) -> bool:
    return "stop" not in node.calls and node.memory == OLD and node.files() == {"data": OLD} and node.uploads() == []


async def test_a_missing_file_is_refused_before_redis_is_stopped(node, stored):
    _put(stored, None)

    ok, message = await _restore(_row(stored))

    assert not ok and "missing" in message and "Redis was not stopped" in message
    assert _untouched(node)


async def test_a_changed_file_is_refused_before_redis_is_stopped(node, stored):
    _put(stored, SAVED + b"!")

    ok, message = await _restore(_row(stored))

    assert not ok and "checksum mismatch" in message
    assert _untouched(node)


async def test_a_backup_that_never_reached_the_server_is_refused_before_redis_is_stopped(node, stored):
    """Such a row carries the path on the node, which is Redis's own live file."""
    ok, message = await _restore(_row(node.dump, checksum=hashlib.sha256(OLD).hexdigest()))

    assert not ok and "not on the server" in message
    assert _untouched(node)


async def test_a_copy_that_is_cut_off_never_becomes_the_data_file(node, stored):
    """scp reports success, and the part that arrived still looks like a dump."""
    node.copied_bytes = 10

    ok, message = await _restore(_row(stored))

    assert not ok and "not complete" in message
    assert _untouched(node)


@pytest.mark.parametrize(
    ("setting", "text"),
    [({"appendonly": "yes"}, "append-only"), ({"role": "slave"}, "replica"), ({"memory": None}, "did not")],
)
async def test_a_redis_that_would_not_keep_the_data_or_does_not_answer_is_left_alone(node, stored, setting, text):
    for name, value in setting.items():
        setattr(node, name, value)

    ok, message = await _restore(_row(stored))

    assert not ok and text in message
    assert node.calls == [] and node.files() == {"data": OLD}


async def test_a_redis_that_cannot_save_is_not_stopped(node, stored):
    """A full disk, for one: what it has in memory would be lost at the stop."""
    node.can_save = False

    ok, message = await _restore(_row(stored))

    assert not ok and "could not save its data" in message
    assert _untouched(node)


async def test_a_restart_that_may_not_happen_now_is_refused_before_redis_is_stopped(node, stored, monkeypatch):
    """Such a guard lets a stop through and refuses the start: Redis would stay off."""

    @contextlib.contextmanager
    def _guard(_host, action, _units):
        if action != "stop":
            raise service_restart.ServiceActionRefused("not done now: a copy is still running")
        yield

    monkeypatch.setattr(service_restart, "_ACTION_GUARDS", [_guard])

    ok, message = await _restore(_row(stored))

    assert not ok and "a copy is still running" in message
    assert _untouched(node)


# --- failures after the stop -------------------------------------------------


def _as_before(node: RedisNode) -> bool:
    return node.memory == OLD and node.files()["data"] == OLD and "before-restore" not in node.files()


async def test_a_stop_that_fails_is_followed_by_a_start(node, stored):
    """It may have been carried out all the same, for example when only its answer was late."""
    node.stop_results = [False]

    ok, message = await _restore(_row(stored))

    assert not ok and "Redis runs on the data it had before" in message
    assert node.calls[-1] == "start" and _as_before(node)


async def test_the_way_back_ends_on_the_present_data_when_redis_saves_nothing_at_its_stop(node, stored):
    node.saves, node.memory, node.swap = False, NEWER, "lost"

    ok, message = await _restore(_row(stored))

    assert not ok and "Redis runs on the data it had before (all of it up to " in message
    assert node.memory == NEWER and node.files() == {"data": NEWER}


@pytest.mark.parametrize("started_by_others", [1, 2])
async def test_a_redis_someone_else_starts_meanwhile_is_no_completed_restore(node, stored, started_by_others):
    """It may run on other data than its file holds by then, and writes that over the file when it is stopped."""
    node.started_by_others = started_by_others

    ok, message = await _restore(_row(stored))

    assert not ok and "Something else started Redis" in message
    assert "Redis runs on the data it had before" in message
    assert _as_before(node)


@pytest.mark.parametrize("started_by_others", [1, 2])
async def test_what_redis_wrote_meanwhile_is_kept_and_named(node, stored, started_by_others):
    """Each attempt to go back sets aside what it finds: a second one must not replace what Redis saved since."""
    node.started_by_others = started_by_others

    _, message = await _restore(_row(stored))

    aside = node.set_aside()
    assert list(aside.values()) == [OLD + WRITTEN * (n + 1) for n in range(started_by_others)]
    assert all(f"{path} holds what was in the data file's place" in message for path in aside)
    assert "data Redis wrote during the restore, so compare it before you remove it" in message


async def test_no_answer_about_redis_is_not_told_as_a_start_by_others(node, stored):
    node.unit_answers = ["Command timed out"]

    ok, message = await _restore(_row(stored))

    assert not ok and "did not say whether Redis stayed off" in message and "Something else" not in message
    assert _as_before(node)


@pytest.mark.parametrize(
    ("configured", "text"),
    [(("no", "other.rdb"), "other.rdb"), (("yes", "dump.rdb"), "append-only file")],
)
async def test_a_redis_that_reads_another_file_after_its_start_is_no_completed_restore(node, stored, configured, text):
    """CONFIG SET without CONFIG REWRITE: the next start takes what the configuration file says."""
    node.configured = configured

    ok, message = await _restore(_row(stored))

    assert not ok and "it did not load the restored data" in message
    assert "Redis runs, but it did not load the data it had before" in message and text in message
    assert node.files()["before-restore"] == OLD
    assert f"That data is in {next(node.directory.glob('*.before-restore-*'))}" in message


@pytest.mark.parametrize("swap", [None, "lost"])
async def test_a_redis_that_is_a_replica_again_after_its_start_is_no_completed_restore(node, stored, swap):
    """It was made a master while it ran: its configuration still names a master, whose data it takes."""
    node.configured_role, node.swap = "slave", swap

    ok, message = await _restore(_row(stored))

    kept = next(node.directory.glob("*.before-restore-*"))
    assert not ok and ("it gives up the restored data" in message) is (swap is None)
    assert "Redis runs, but it gives up the data it had before: since its start it is a replica" in message
    assert f"That data is in {kept}" in message and node.files()["before-restore"] == OLD


@pytest.mark.parametrize("failed_at", ["stop", "swap"])
async def test_the_previous_data_survives_a_redis_that_writes_over_the_data_file(node, stored, failed_at):
    """The configuration names an append-only file: Redis runs on that, and its next save replaces dump.rdb."""
    node.configured = ("yes", "dump.rdb")
    node.stop_answer_lost = failed_at == "stop"
    node.swap = "lost" if failed_at == "swap" else None

    _, message = await _restore(_row(stored))
    await asyncio.to_thread(node._save)

    kept = next(node.directory.glob("*.before-restore-*"))
    assert "Redis runs, but it did not load the data it had before" in message
    assert f"That data is in {kept}" in message
    assert node.files()["data"] != OLD and node.files()["before-restore"] == OLD


@pytest.mark.parametrize(
    ("started_by_others", "unit_answers", "text"),
    [(4, [], "Redis is running"), (0, ["Command timed out"] * 5, "did not say whether Redis runs")],
)
async def test_files_put_back_while_redis_may_have_run_are_told_as_that(
    node, stored, started_by_others, unit_answers, text
):
    """Each try exchanges the files, and none finds Redis off: the exchange did not fail, and proves little."""
    node.started_by_others, node.unit_answers = started_by_others, unit_answers

    ok, message = await _restore(_row(stored))

    kept = next(node.directory.glob("*.before-restore-*"))
    assert not ok and "was put back in its place" in message and "could not be put back" not in message
    assert text in message and "Redis may have run meanwhile" in message
    assert f"The data it had before is in {kept}" in message and node.files()["before-restore"] == OLD


async def test_a_redis_that_is_back_and_loads_slowly_is_not_stopped_again(node, stored):
    node.swap, node.deaf_answers = "lost", 2

    ok, message = await _restore(_row(stored))

    assert not ok and "Redis runs on the data it had before" in message
    assert node.calls.count("stop") == 2, "one for the restore and one for the way back"
    assert _as_before(node)


@pytest.mark.parametrize("how", ["lost", "half", "late"])
async def test_a_swap_that_fails_ends_with_redis_on_its_previous_data(node, stored, how):
    node.swap = how

    ok, message = await _restore(_row(stored))

    assert not ok and "Redis runs on the data it had before" in message
    assert _as_before(node) and node.files() == {"data": OLD}


async def test_a_swap_that_runs_after_the_restore_has_ended_does_nothing(node, stored):
    node.swap = "after"
    await _restore(_row(stored))
    assert node.files() == {"data": OLD}

    done, _ = await asyncio.to_thread(node._shell, node.late_command)

    assert not done and node.files() == {"data": OLD}


async def test_a_sudo_that_refuses_once_at_the_swap_does_not_lose_the_previous_data(node, stored):
    """Taken for "there is no data file", it would let the next part replace that file without keeping it."""
    node.no_sudo = ("&& sudo mv -f -T", "call")

    ok, message = await _restore(_row(stored))

    assert not ok and "Redis runs on the data it had before" in message
    assert _as_before(node) and node.files() == {"data": OLD}


async def test_a_sudo_that_refuses_one_line_of_the_way_back_is_not_taken_for_an_answer(node, stored):
    """Every question answered with "no" looks as if there were nothing to put back."""
    _put(stored, b"not a dump")
    node.no_sudo = ("sudo mv -n -T", "line")

    ok, message = await _restore(_row(stored, checksum=hashlib.sha256(b"not a dump").hexdigest()))

    assert not ok and "Redis runs on the data it had before" in message
    assert _as_before(node)


@pytest.mark.parametrize(("begins_at", "kept"), [("&& sudo mv -f -T", "data"), ("sudo mv -n -T", "before-restore")])
async def test_a_sudo_that_refuses_from_then_on_is_told_with_what_can_still_be_known(node, stored, begins_at, kept):
    """Redis can't be started any more, and the files can't be listed. Its state can be asked without sudo."""
    _put(stored, b"not a dump")
    node.no_sudo = (begins_at, "always")

    ok, message = await _restore(_row(stored, checksum=hashlib.sha256(b"not a dump").hexdigest()))

    assert not ok and node.memory is None and node.files()[kept] == OLD
    assert "could not be put back" in message and "Redis is stopped" in message
    assert "did not say which files this restore left" in message


async def test_a_node_that_makes_no_second_names_ends_with_redis_on_its_old_data(node, stored):
    """That is why the swap fails. The data file was never replaced, so nothing speaks against a start."""
    node.no_hard_links = True

    ok, message = await _restore(_row(stored))

    assert not ok and "Failed to move backup file" in message and "Redis runs on the data it had before" in message
    assert _as_before(node) and node.files() == {"data": OLD}


async def test_previous_data_without_a_second_name_is_told_to_be_in_the_data_file_only(node, stored):
    node.no_hard_links, node.configured = True, ("no", "other.rdb")

    ok, message = await _restore(_row(stored))

    assert not ok and f"That data is in {node.dump} only" in message and node.files()["data"] == OLD


async def test_a_backup_redis_does_not_run_on_is_taken_out_again(node, stored):
    _put(stored, b"not a dump")
    row = _row(stored, checksum=hashlib.sha256(b"not a dump").hexdigest())

    ok, message = await _restore(row)

    assert not ok and "Redis runs on the data it had before" in message
    assert _as_before(node)
    assert node.files()["failed-restore"] == b"not a dump" and "failed-restore-" in message
    assert stored.exists(), "the stored backup is not the restore's to remove"


async def test_a_cancelled_restore_still_ends_with_redis_on_its_previous_data(node, stored):
    node.hang_next_start = True
    task = asyncio.create_task(_restore(_row(stored)))
    await eventually(lambda: node.hanging, watch=task)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert _as_before(node)


async def test_a_second_cancel_does_not_end_the_way_back(node, stored, monkeypatch):
    _put(stored, b"not a dump")
    row = _row(stored, checksum=hashlib.sha256(b"not a dump").hexdigest())
    started = node.systemctl
    hung = asyncio.Event()

    async def _hang_in_the_way_back(base, action, timeout=0):
        if action == "stop" and node.calls.count("stop") == 1 and not hung.is_set():
            hung.set()
            await asyncio.Event().wait()
        return await started(base, action)

    monkeypatch.setattr(redis_restore, "systemctl_redis", _hang_in_the_way_back)
    task = asyncio.create_task(_restore(row))
    await eventually(hung.is_set, watch=task)

    task.cancel()
    await asyncio.wait({task})

    assert _as_before(node)


async def test_a_cancel_after_redis_is_back_does_not_take_its_data_away_again(node, stored):
    """The copy that was never used is removed last. Without it, one more try would take the data for the copy."""
    node.swap, node.hang_last_cleanup = "lost", True
    task = asyncio.create_task(_restore(_row(stored)))
    await eventually(lambda: node.hanging, watch=task)

    task.cancel()
    await asyncio.wait({task})

    assert node.memory == OLD and node.files()["data"] == OLD and "failed-restore" not in node.files()


async def test_a_connection_lost_on_the_way_back_is_tried_again(node, stored):
    node.swap, node.stop_results = "lost", [True, False]

    ok, message = await _restore(_row(stored))

    assert not ok and "Redis runs on the data it had before" in message
    assert _as_before(node)


async def test_when_redis_cannot_be_brought_back_the_answer_says_so_and_names_the_data(node, stored):
    _put(stored, b"not a dump")
    node.stop_results = [True, False, False, False]
    row = _row(stored, checksum=hashlib.sha256(b"not a dump").hexdigest())

    ok, message = await _restore(row)

    assert not ok and "could not be put back" in message and "Redis is stopped" in message
    kept = next(node.directory.glob("*.before-restore-*"))
    assert str(kept) in message and node.files()["before-restore"] == OLD


@pytest.mark.parametrize(
    ("unit_answers", "text"),
    [
        ([], "Redis is running and may be serving the restored data"),
        (
            [None, "Command timed out"],
            "did not say whether Redis runs: if it does, it may be serving the restored data",
        ),
    ],
)
async def test_a_redis_left_on_the_restored_data_is_told_as_that(node, stored, unit_answers, text):
    """It loads too slowly, and can't be stopped any more: the restored data may be live."""
    node.deaf_answers, node.stop_results, node.unit_answers = 1000, [True, False, False, False], unit_answers

    ok, message = await _restore(_row(stored))

    assert not ok and node.memory == SAVED
    assert "could not be put back" in message and text in message


@pytest.mark.parametrize(
    ("unit_answers", "text"),
    [([], "Redis is stopped"), ([None, "Command timed out"], "Redis may be stopped")],
)
async def test_a_redis_that_does_not_start_again_is_not_told_as_started(node, stored, unit_answers, text):
    node.swap, node.start_results, node.unit_answers = "lost", [False, False, False], unit_answers

    ok, message = await _restore(_row(stored))

    assert not ok and node.memory is None
    assert text in message and "Failed to start Redis" in message and "runs on" not in message
    assert f"in its place in {node.dump}" in message and node.files()["data"] == OLD
    assert str(next(node.directory.glob("*.unused-restore-*"))) in message, "each file that is left is named"


async def test_a_redis_that_was_never_stopped_is_not_told_as_stopped(node, stored):
    """sudo refuses the stop and every start, and Redis runs on as if nothing had been asked."""
    node.stop_results, node.start_results = [False], [False, False, False]

    ok, message = await _restore(_row(stored))

    assert not ok and "Redis runs on the data it had before" in message
    assert _as_before(node) and node.files() == {"data": OLD}
