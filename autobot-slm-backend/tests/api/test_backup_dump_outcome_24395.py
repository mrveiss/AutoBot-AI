# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A backup is completed only when the dump it is a copy of succeeded (#24395).

The node is a scratch directory. Its shell lines are really run there, by ``sh`` as a login shell that
may not know ``pipefail``; ``scp`` and Redis are played by the stand-ins below.
"""

from __future__ import annotations

import asyncio
import gzip
import importlib
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from services import backup_jobs, redis_save
from testkit.fake_async_session import FakeAsyncSession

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
Backup = _real_orm.REAL_MODULES["models.database"].Backup

NODE = SimpleNamespace(ip_address="192.0.2.10", ssh_user="autobot", ssh_port=22)
OLD = b"REDIS rows of an earlier save"
NOW = b"REDIS rows of now"


def _program(path: Path, text: str) -> None:
    path.write_text(f"#!/bin/sh\n{text}\n", encoding="utf-8")
    path.chmod(0o755)


class _Node:
    """The node's shell, and a copy that works."""

    def __init__(self, root: Path) -> None:
        self.root = self.data_dir = root
        self.copies = 0
        self.copied_mode: int | None = None
        self.bin = root / "bin"
        self.bin.mkdir()
        _program(self.bin / "sudo", 'exec "$@"')
        _program(self.bin / "su", 'exec sh -c "$4"')  # su - postgres -c <line>

    def _shell(self, command: str):
        env = {**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}"}
        done = subprocess.run(["sh", "-c", command], env=env, umask=0o022, capture_output=True, text=True, check=False)
        return done.returncode == 0, done.stdout + done.stderr

    def _copy(self, source: str, target: str) -> None:
        self.copies += 1
        original = Path(source.partition(":")[2])
        self.copied_mode = original.stat().st_mode & 0o777
        Path(target).write_bytes(original.read_bytes())

    async def run(self, cmd: list, timeout: int = 0, stdin: bytes | None = None):
        if cmd[0].endswith("scp"):
            await asyncio.to_thread(self._copy, cmd[-2], cmd[-1])
            return True, ""
        return await asyncio.to_thread(self._shell, cmd[-1])


class _RedisNode(_Node):
    """Redis as a backup sees it. Its clock moves one second a question; a save takes ``save_takes`` of them."""

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.dump = root / "dump.rdb"
        self.dump.write_bytes(OLD)
        self.clock, self.last_save, self.run_id = 1000, 900, "first"
        self.same_second = 0  # questions during which the clock stands still
        self.save_takes = 0
        self.saving: tuple[bytes, int] | None = None  # what the running save holds, and the questions it still takes
        self.save_fails = False
        self.restarts_while_saving = False
        self.refusals: list[str] = []  # what BGSAVE answers before it agrees
        self.config_answers = True
        self.looks = 0  # questions about the state since the last save was started

    def start_saving(self, content: bytes) -> None:
        self.saving, self.looks = (content, self.save_takes), 0

    def _time_passes(self) -> None:
        if self.same_second:
            self.same_second -= 1
        else:
            self.clock += 1
        if self.saving is None:
            return
        content, left = self.saving
        if self.restarts_while_saving:
            self.saving, self.run_id, self.last_save = None, "second", self.clock
        elif left > 0:
            self.saving = (content, left - 1)
        else:
            self.saving = None
            if not self.save_fails:
                self.dump.write_bytes(content)
                self.last_save = self.clock

    def _bgsave(self) -> str:
        if self.saving:
            return "(error) ERR Background save already in progress\n"
        if self.refusals:
            return self.refusals.pop(0)
        self.start_saving(NOW)
        return "Background saving started\n"

    async def run(self, cmd: list, timeout: int = 0, stdin: bytes | None = None):
        command = cmd[-1]
        if command.startswith("CONFIG GET"):
            answer = f"dir\n{self.data_dir}\ndbfilename\ndump.rdb\n" if self.config_answers else "(error) NOPERM\n"
            return True, answer
        if command == "BGSAVE":
            return True, self._bgsave()
        if command.startswith("TIME"):
            self.looks += 1
            await asyncio.to_thread(self._time_passes)
            fields = f"rdb_bgsave_in_progress:{int(bool(self.saving))}\r\nrdb_last_save_time:{self.last_save}\r\n"
            return True, f"{self.clock}\n123456\n# Server\r\nrun_id:{self.run_id}\r\n# Persistence\r\n{fields}"
        return await super().run(cmd, timeout, stdin)


@pytest.fixture()
def place(tmp_path, monkeypatch):
    """Put a stand-in where the service reaches its node."""
    storage = tmp_path / "storage"
    storage.mkdir()
    (tmp_path / "node").mkdir()
    monkeypatch.setattr(backup_service, "BACKUP_STORAGE_DIR", storage)
    monkeypatch.setattr(backup_service, "_NODE_STAGING_DIR", str(tmp_path / "node"))
    monkeypatch.setattr(redis_save, "_POLL_S", 0)
    # redis-cli itself is not part of the stand-in: the commands come as they are
    auth = SimpleNamespace(remote=lambda *commands: " && ".join(commands), stdin=None)
    monkeypatch.setattr(backup_service, "redis_cli_auth", lambda: auth)

    def _place(kind: type[_Node]):
        node = kind(tmp_path / "node")
        monkeypatch.setattr(backup_service, "run_command", node.run)
        return node

    return _place


async def _back_up(service_type: str):
    """Make a backup the way its job does; return (success, message, its entry)."""
    row = Backup(backup_id="bk1", node_id="n1", service_type=service_type, status="pending")
    service = backup_service.BackupService.__new__(backup_service.BackupService)
    execute = {"redis": service.execute_redis_backup, "postgres": service.execute_postgres_backup}[service_type]
    ok, message = await execute(FakeAsyncSession(default_result=[row]), "bk1", NODE)
    return ok, message, row


def _content(row) -> bytes:
    return Path(row.backup_path).read_bytes()


# --- PostgreSQL --------------------------------------------------------------


@pytest.mark.parametrize("written", ["", "echo 'CREATE ROLE one;'; "])
async def test_a_dump_that_fails_at_once_or_half_way_is_a_failed_backup(place, written):
    node = place(_Node)
    _program(node.bin / "pg_dumpall", f"{written}echo 'could not connect to the server' >&2; exit 1")

    ok, message, row = await _back_up("postgres")

    assert not ok and row.status == "failed" and row.error == message
    assert "pg_dumpall failed" in message and "could not connect to the server" in message
    assert row.backup_path is None and node.copies == 0
    assert list(node.root.glob("slm-pg-*")) == [], "what was written of the dump must not stay on the node"


async def test_contrast_a_whole_dump_is_completed(place):
    node = place(_Node)
    _program(node.bin / "pg_dumpall", 'echo "CREATE ROLE one; -- $*"')

    ok, message, row = await _back_up("postgres")

    assert ok, message
    assert gzip.decompress(_content(row)) == b"CREATE ROLE one; -- --clean --if-exists\n"
    assert list(node.root.glob("slm-pg-*")) == []


async def test_the_dump_is_readable_by_its_owner_only_and_still_fetched(place):
    """The shell that creates it runs as the SSH user, and ``mv`` keeps the mode of the .partial file."""
    node = place(_Node)
    _program(node.bin / "pg_dumpall", "echo 'CREATE ROLE one;'")

    ok, message, _ = await _back_up("postgres")

    assert ok, message
    assert node.copied_mode == 0o600


# --- Redis -------------------------------------------------------------------


async def test_a_short_save_is_recognised_at_the_first_look(place):
    """It has ended before Redis is asked about it: the time from before the save tells."""
    node = place(_RedisNode)

    ok, message, row = await _back_up("redis")

    assert ok, message
    assert node.looks == 1
    assert _content(row) == NOW


async def test_a_data_directory_with_an_unusual_name_is_backed_up(place):
    node = place(_RedisNode)
    node.data_dir = node.root / "redis's data"
    node.data_dir.mkdir()
    node.dump = node.data_dir / "dump.rdb"

    ok, message, row = await _back_up("redis")

    assert ok, message
    assert _content(row) == NOW


async def test_a_backup_during_a_restore_on_the_node_fails_at_once_with_the_reason(place, monkeypatch):
    """It would hold the restored data, which may be taken out again."""
    node = place(_RedisNode)
    monkeypatch.setattr(backup_jobs, "_held", {"restore-of:bk0", "restore-on:n1"})

    ok, message, row = await _back_up("redis")

    assert not ok and row.status == "failed" and row.error == message
    assert "A restore is running on this node" in message and node.copies == 0 and node.looks == 0


async def test_a_longer_save_is_waited_for(place):
    node = place(_RedisNode)
    node.save_takes = 3

    ok, message, row = await _back_up("redis")

    assert ok, message
    assert node.looks == 4 and _content(row) == NOW


async def test_a_save_that_fails_makes_the_backup_failed(place):
    node = place(_RedisNode)
    node.save_fails = True

    ok, message, row = await _back_up("redis")

    assert not ok and row.status == "failed" and "could not save its data" in row.error
    assert row.backup_path is None and node.copies == 0, "the file there is the one of an earlier save"


async def test_a_save_that_does_not_end_in_time_makes_the_backup_failed(place, monkeypatch):
    monkeypatch.setattr(redis_save, "REDIS_SAVE_TIMEOUT_S", 0)
    node = place(_RedisNode)
    node.save_takes = 1000

    ok, _, row = await _back_up("redis")

    assert not ok and row.status == "failed" and "did not finish saving" in row.error
    assert node.copies == 0


async def test_a_save_that_was_running_already_is_waited_for_and_not_taken(place):
    """It holds the data of when it began, which was before the backup was asked for."""
    node = place(_RedisNode)
    node.save_takes = 2
    node.start_saving(OLD)

    ok, message, row = await _back_up("redis")

    assert ok, message
    assert _content(row) == NOW


async def test_an_earlier_save_that_does_not_end_makes_the_backup_failed(place, monkeypatch):
    monkeypatch.setattr(redis_save, "REDIS_SAVE_TIMEOUT_S", 0)
    node = place(_RedisNode)
    node.save_takes = 1000
    node.start_saving(OLD)

    ok, _, row = await _back_up("redis")

    assert not ok and "busy with an earlier save" in row.error and node.copies == 0


async def test_a_save_within_the_second_of_the_one_before_is_still_told_apart(place):
    """Redis counts whole seconds, so the save is asked for only once that second is over."""
    node = place(_RedisNode)
    node.last_save = node.clock
    node.same_second = 2  # long enough for a save to start and end

    ok, message, row = await _back_up("redis")

    assert ok, message
    assert _content(row) == NOW


async def test_a_rewrite_of_the_append_only_file_is_waited_for(place):
    node = place(_RedisNode)
    node.refusals = ["(error) ERR Another child process is active (AOF?): can't BGSAVE right now.\n"]

    ok, message, row = await _back_up("redis")

    assert ok, message
    assert _content(row) == NOW


async def test_any_other_refusal_makes_the_backup_failed_with_what_redis_said(place):
    node = place(_RedisNode)
    node.refusals = ["(error) NOPERM this user has no permissions to run the 'bgsave' command\n"]

    ok, _, row = await _back_up("redis")

    assert not ok and row.status == "failed" and "NOPERM" in row.error and node.copies == 0


async def test_a_restart_during_the_save_is_not_taken_for_its_end(place):
    """A start sets the time of the last save too, although nothing was saved."""
    node = place(_RedisNode)
    node.restarts_while_saving = True

    ok, _, row = await _back_up("redis")

    assert not ok and "restarted" in row.error and node.copies == 0


async def test_without_the_place_of_its_data_no_file_is_guessed(place):
    node = place(_RedisNode)
    node.config_answers = False

    ok, _, row = await _back_up("redis")

    assert not ok and "where it keeps its data" in row.error and node.copies == 0
