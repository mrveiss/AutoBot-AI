# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A backup is completed only when its file is on the server and is the file the node had (#24375)."""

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

DATA = b"REDIS rows"
NEWER = b"REDIS rows and one more"
NODE = SimpleNamespace(ip_address="192.0.2.10", ssh_user="autobot", ssh_port=22)
FIRST_CONNECTION = "Warning: Permanently added '192.0.2.10' to the list of known hosts.\n"


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


class _Node:
    """The node as a backup reaches it: one file, and a copy that may go wrong."""

    def __init__(self) -> None:
        self.content = DATA
        self.saved_before_the_copy: bytes | None = None  # Redis saves again after the first checksum
        self.copied_bytes: int | None = None  # None: the whole file
        self.copy_answer = (True, "")
        self.gives_checksums = True
        self.greeting = ""

    def _copy(self, target: str) -> None:
        if self.saved_before_the_copy is not None:
            self.content = self.saved_before_the_copy
        if self.copied_bytes != 0:
            Path(target).write_bytes(self.content[: self.copied_bytes])

    async def run(self, cmd: list, timeout: int = 0, stdin: bytes | None = None):
        command = cmd[-1]
        if cmd[0].endswith("scp"):
            await asyncio.to_thread(self._copy, command)
            return self.copy_answer
        if command.startswith("stat "):
            return True, f"{self.greeting}{len(self.content)}\n"
        if command.startswith("sha256sum "):
            return True, self.greeting + (f"{_sha256(self.content)}\n" if self.gives_checksums else "")
        return True, ""


@pytest.fixture()
def storage(tmp_path, monkeypatch) -> Path:
    directory = tmp_path / "storage"
    directory.mkdir()
    monkeypatch.setattr(backup_service, "BACKUP_STORAGE_DIR", directory)
    return directory


@pytest.fixture()
def node(storage, monkeypatch) -> _Node:
    fake = _Node()
    monkeypatch.setattr(backup_service, "run_command", fake.run)
    monkeypatch.setattr(backup_service, "save_redis_data", AsyncMock(return_value=None))
    return fake


def _service():
    service = backup_service.BackupService.__new__(backup_service.BackupService)
    auth = SimpleNamespace(remote=lambda command: command, stdin=None)
    service._discover_redis_config = AsyncMock(return_value=(auth, "/data/dump.rdb"))
    return service


async def _back_up(service_type: str = "redis"):
    """Make a backup the way its job does; return (success, message, its entry)."""
    row = Backup(backup_id="bk1", node_id="n1", service_type=service_type, status="pending")
    service = _service()
    execute = {"redis": service.execute_redis_backup, "postgres": service.execute_postgres_backup}[service_type]
    ok, message = await execute(FakeAsyncSession(default_result=[row]), "bk1", NODE)
    return ok, message, row


# --- the copy ----------------------------------------------------------------


@pytest.mark.parametrize("service_type", ["redis", "postgres"])
async def test_a_copy_that_failed_makes_the_backup_failed_with_the_reason(node, storage, service_type):
    node.copied_bytes = 0
    node.copy_answer = (False, "autobot@192.0.2.10: Permission denied (publickey).")

    ok, message, row = await _back_up(service_type)

    assert not ok and row.status == "failed" and row.error == message
    assert "copy to the server failed" in message and "Permission denied" in message
    assert "autobot@" not in message, "the page shows this text"
    assert row.backup_path is None and row.checksum is None, "the file on the node is not the backup"


async def test_what_arrived_of_a_cut_off_copy_goes_with_the_entry(node, storage):
    node.copied_bytes = 4
    node.copy_answer = (False, "Command timed out")

    _, _, row = await _back_up()

    assert row.status == "failed" and "timed out" in row.error
    assert [str(path) for path in storage.iterdir()] == [row.backup_path] and row.size_bytes == 4
    ok, message = await _service().delete_backup(FakeAsyncSession(default_result=[row]), "bk1")
    assert ok, message
    assert list(storage.iterdir()) == []


@pytest.mark.parametrize("service_type", ["redis", "postgres"])
async def test_a_copy_that_differs_makes_the_backup_failed_with_the_reason(node, service_type):
    node.copied_bytes = 4  # and scp reports success

    ok, message, row = await _back_up(service_type)

    assert not ok and row.status == "failed" and row.error == message
    assert "differs from the file on the node" in message
    assert row.checksum is None, "a damaged file must not be recorded with its own checksum"


async def test_a_copy_nothing_can_be_compared_with_is_failed(node):
    node.gives_checksums = False

    ok, message, row = await _back_up()

    assert not ok and row.status == "failed" and "could not be compared" in message


async def test_a_file_the_node_does_not_have_is_failed(node, storage):
    node.content = b""

    ok, message, row = await _back_up()

    assert not ok and row.status == "failed" and "missing, empty or not readable" in message
    assert list(storage.iterdir()) == []


@pytest.mark.parametrize("service_type", ["redis", "postgres"])
@pytest.mark.parametrize("greeting", ["", FIRST_CONNECTION])
async def test_contrast_a_whole_copy_is_completed(node, service_type, greeting):
    node.greeting = greeting

    ok, message, row = await _back_up(service_type)

    assert ok, message
    assert (row.status, row.error, row.checksum, row.size_bytes) == ("completed", None, _sha256(DATA), len(DATA))
    assert await asyncio.to_thread(Path(row.backup_path).read_bytes) == DATA


async def test_contrast_redis_saving_again_before_the_copy_is_no_damage(node):
    """The copy is then the whole new file, which the first checksum does not belong to."""
    node.saved_before_the_copy = NEWER

    ok, message, row = await _back_up()

    assert ok, message
    assert row.status == "completed" and row.checksum == _sha256(NEWER)


# --- the check ---------------------------------------------------------------


@pytest.fixture()
def check(storage, monkeypatch):
    """``verify_backup_integrity`` of a stored entry."""

    async def _check(path: Path, checksum: str | None):
        row = Backup(
            backup_id="bk1",
            node_id="n1",
            service_type="redis",
            status="completed",
            backup_path=str(path),
            checksum=checksum,
            size_bytes=len(DATA),
        )

        @contextlib.asynccontextmanager
        async def _session():
            yield FakeAsyncSession(default_result=[row])

        database = SimpleNamespace(db_service=SimpleNamespace(session=_session))
        monkeypatch.setitem(sys.modules, "services.database", database)
        answer = await _service().verify_backup_integrity("bk1")
        assert (row.status, row.error, row.backup_path) == ("completed", None, str(path)), "a check changes nothing"
        return answer

    return _check


async def _write(path: Path, content: bytes = DATA) -> Path:
    await asyncio.to_thread(path.write_bytes, content)
    return path


@pytest.mark.parametrize("checksum", [None, _sha256(DATA)])
async def test_a_file_that_cannot_be_read_is_never_valid(check, storage, checksum):
    unreadable = storage / "bk1.rdb"
    unreadable.mkdir()  # it exists, and opening it fails

    answer = await check(unreadable, checksum)

    assert answer["valid"] is False and "missing or cannot be read" in answer["error"]


async def test_a_backup_without_a_stored_checksum_is_never_valid(check, storage):
    answer = await check(await _write(storage / "bk1.rdb"), None)

    assert answer["valid"] is False and "No stored checksum" in answer["error"]


async def test_an_old_entry_with_the_path_on_the_node_says_that_its_file_is_not_on_the_server(check, tmp_path):
    """Even where the server has a file of that name: it is the server's own data, not the backup."""
    answer = await check(await _write(tmp_path / "dump.rdb"), _sha256(DATA))

    assert answer["valid"] is False and answer["error"] == "The file of this backup is not on the server"


@pytest.mark.parametrize("there", [True, False])
async def test_a_file_in_an_earlier_storage_directory_is_checked_like_any_other(check, tmp_path, there):
    """The server starts the name of each file it keeps with the backup's id; its directory can change."""
    earlier = tmp_path / "bk1_20260101_000000.rdb"
    if there:
        await _write(earlier)

    answer = await check(earlier, _sha256(DATA))

    assert answer["valid"] is there and ("missing" in answer.get("error", "")) is not there


@pytest.mark.parametrize(("content", "valid"), [(DATA, True), (NEWER, False)])
async def test_contrast_the_checksum_decides_when_there_is_one(check, storage, content, valid):
    answer = await check(await _write(storage / "bk1.rdb", content), _sha256(DATA))

    assert answer["valid"] is valid
