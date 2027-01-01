# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A restore that fails leaves Redis running on the data it had (#24367).

The node is a directory: the file commands the restore sends over SSH are really run there by ``sh``
(``sudo`` is a pass-through), so what is asserted is what ends up in the files. ``systemctl``,
``redis-cli`` and ``scp`` are played by :class:`_RedisNode`, which behaves like Redis where it
matters here: it writes its data when it is asked to, and when it is stopped unless it has no save
rules, and it does not run on a file that is not a dump.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import importlib
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from autobot_shared.eventually import eventually
from services import redis_save
from testkit.fake_async_session import FakeAsyncSession

sys.path.insert(0, str(Path(__file__).resolve().parent))
_real_orm = importlib.import_module("_real_orm_import")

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

OLD = b"REDIS old rows"
NEWER = b"REDIS old rows and one that no save has seen"
SAVED = b"REDIS rows of the backup, rather more of them"
NODE = SimpleNamespace(ip_address="192.0.2.10", ssh_user="autobot", ssh_port=22)


class _RedisNode:
    """The node as the restore reaches it. ``memory`` is the data Redis runs on, None while it is stopped."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.directory = root / "redis's data"  # a name that only a quoted command survives
        self.dump = self.directory / "dump.rdb"
        self.memory: bytes | None = OLD
        self.saves = True  # when it is stopped
        self.can_save = True
        self.last_save, self.clock = 900, 1000
        self.appendonly = "no"
        self.role = "master"
        self.copied_bytes: int | None = None
        self.stop_results: list[bool] = []  # what the next stops report; True once it is empty
        self.swap: str | None = None  # "lost": never ran; "half": ended between its two halves; "late": runs later
        self.late_command: str | None = None
        self.started_by_others = 0  # so many times Redis is started again right after a stop
        self.deaf_answers = 0  # questions after the swap that Redis does not answer
        self.hang_next_start = False
        self.hang_last_cleanup = False
        self.hanging = False
        self.calls: list[str] = []
        self.directory.mkdir()
        self.dump.write_bytes(OLD)
        (root / "bin").mkdir()
        (root / "bin" / "sudo").write_text('#!/bin/sh\nexec "$@"\n', encoding="utf-8")
        (root / "bin" / "sudo").chmod(0o755)

    def _save(self) -> None:
        temp = self.directory / "temp.rdb"  # Redis never writes into the file it has
        temp.write_bytes(self.memory)
        os.replace(temp, self.dump)

    def _load(self) -> None:
        content = self.dump.read_bytes() if self.dump.exists() else b"REDIS"
        self.memory = content if content.startswith(b"REDIS") else None

    async def systemctl(self, _base: list, action: str, timeout: int = 0):
        self.calls.append(action)
        if action == "stop":
            if self.stop_results and not self.stop_results.pop(0):
                return False, "Connection refused"
            if self.memory is not None and self.saves:
                self._save()
            self.memory = None
            if self.started_by_others:
                self.started_by_others -= 1
                self._load()
        elif self.memory is None:
            if self.late_command:
                command, self.late_command = self.late_command, None
                await asyncio.to_thread(self._shell, command)
            self._load()
            if self.hang_next_start:
                self.hang_next_start, self.hanging = False, True
                await asyncio.Event().wait()
        return True, ""

    def _copy(self, source: str, target: str) -> None:
        Path(target.partition(":")[2]).write_bytes(Path(source).read_bytes()[: self.copied_bytes])

    def _shell(self, command: str):
        env = {**os.environ, "PATH": f"{self.root / 'bin'}:{os.environ['PATH']}"}
        done = subprocess.run(["sh", "-c", command], env=env, capture_output=True, text=True, check=False)
        return done.returncode == 0, done.stdout + done.stderr

    def _answer_of_redis(self, command: str) -> tuple[bool, str]:
        """What ``redis-cli`` prints for *command*."""
        if self.memory is None:
            return False, "Could not connect to Redis"
        if "CONFIG GET" in command:
            settings = f"dir\n{self.directory}\ndbfilename\ndump.rdb\nappendonly\n{self.appendonly}\n"
            return True, f"{settings}# Replication\r\nrole:{self.role}\r\n"
        if "BGSAVE" in command:
            self.calls.append("save")
            if self.can_save:
                self._save()
                self.last_save = self.clock
            return True, "Background saving started\n"
        if "INFO persistence" in command:
            self.clock += 1
            saves = f"rdb_bgsave_in_progress:0\r\nrdb_last_save_time:{self.last_save}\r\n"
            return True, f"{self.clock}\n5\n# Server\r\nrun_id:one\r\n# Persistence\r\n{saves}"
        if self.deaf_answers and "stop" in self.calls:
            self.deaf_answers -= 1
            return True, "LOADING Redis is loading the dataset in memory\n"
        return True, "PONG\n3\n"

    async def run(self, cmd: list, timeout: int = 0, stdin: bytes | None = None):
        command = cmd[-1]
        if cmd[0].endswith("scp"):
            self.calls.append("copy")
            self._copy(cmd[-2], command)
            return True, ""
        if "redis-cli" in command:
            return await asyncio.to_thread(self._answer_of_redis, command)
        if command.startswith("systemctl is-active"):
            return (True, "active\n") if self.memory is not None else (False, "inactive\n")
        if "ln -T" in command and self.swap:
            how, self.swap = self.swap, None
            if how == "late":
                self.late_command = command
                return False, "Command timed out"
            if how == "half":
                await asyncio.to_thread(self._shell, command.partition(" && sudo mv")[0])
            return False, "Connection closed"
        if self.hang_last_cleanup and "stop" in self.calls and command.startswith("sudo rm -f"):
            self.hanging = True
            await asyncio.Event().wait()
        return await asyncio.to_thread(self._shell, command)

    def files(self) -> dict[str, bytes]:
        """What lies in Redis's directory: "data", or the part of the name that tells its use (without the token)."""
        found = {}
        for path in self.directory.iterdir():
            use = re.sub(r"-\d{8}T.*", "", path.name.removeprefix("dump.rdb").removeprefix("."))
            found[use or "data"] = path.read_bytes()
        return found

    def uploads(self) -> list[Path]:
        return list(self.root.glob("slm-restore-*"))


@pytest.fixture()
def node(tmp_path, monkeypatch) -> _RedisNode:
    fake = _RedisNode(tmp_path)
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


def _untouched(node: _RedisNode) -> bool:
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


def _as_before(node: _RedisNode) -> bool:
    return node.memory == OLD and node.files()["data"] == OLD and "before-restore" not in node.files()


async def test_a_stop_that_fails_is_followed_by_a_start(node, stored):
    """It may have been carried out all the same, for example when only its answer was late."""
    node.stop_results = [False]

    ok, message = await _restore(_row(stored))

    assert not ok and "Redis runs again on the data it had before" in message
    assert node.calls[-1] == "start" and _as_before(node)


async def test_the_way_back_ends_on_the_present_data_when_redis_saves_nothing_at_its_stop(node, stored):
    node.saves, node.memory, node.swap = False, NEWER, "lost"

    ok, message = await _restore(_row(stored))

    assert not ok and "Redis runs again on the data it had before (all of it up to " in message
    assert node.memory == NEWER and node.files() == {"data": NEWER}


@pytest.mark.parametrize("started_by_others", [1, 2])
async def test_a_redis_someone_else_starts_meanwhile_is_no_completed_restore(node, stored, started_by_others):
    """It may run on other data than its file holds by then, and writes that over the file when it is stopped."""
    node.started_by_others = started_by_others

    ok, message = await _restore(_row(stored))

    assert not ok and "Something else started Redis" in message
    assert "Redis runs again on the data it had before" in message
    assert _as_before(node)


async def test_a_redis_that_is_back_and_loads_slowly_is_not_stopped_again(node, stored):
    node.swap, node.deaf_answers = "lost", 2

    ok, message = await _restore(_row(stored))

    assert not ok and "Redis runs again on the data it had before" in message
    assert node.calls.count("stop") == 2, "one for the restore and one for the way back"
    assert _as_before(node)


@pytest.mark.parametrize("how", ["lost", "half", "late"])
async def test_a_swap_that_fails_ends_with_redis_on_its_previous_data(node, stored, how):
    node.swap = how

    ok, message = await _restore(_row(stored))

    assert not ok and "Redis runs again on the data it had before" in message
    assert _as_before(node) and node.files() == {"data": OLD}


async def test_a_backup_redis_does_not_run_on_is_taken_out_again(node, stored):
    _put(stored, b"not a dump")
    row = _row(stored, checksum=hashlib.sha256(b"not a dump").hexdigest())

    ok, message = await _restore(row)

    assert not ok and "Redis runs again on the data it had before" in message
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

    assert _as_before(node) and "failed-restore" not in node.files()


async def test_a_connection_lost_on_the_way_back_is_tried_again(node, stored):
    node.swap, node.stop_results = "lost", [True, False]

    ok, message = await _restore(_row(stored))

    assert not ok and "Redis runs again on the data it had before" in message
    assert _as_before(node)


async def test_when_redis_cannot_be_brought_back_the_answer_says_so_and_names_the_data(node, stored):
    _put(stored, b"not a dump")
    node.stop_results = [True, False, False, False]
    row = _row(stored, checksum=hashlib.sha256(b"not a dump").hexdigest())

    ok, message = await _restore(row)

    assert not ok and "could not be put back" in message and "runs again" not in message
    kept = next(node.directory.glob("*.before-restore-*"))
    assert str(kept) in message and node.files()["before-restore"] == OLD
