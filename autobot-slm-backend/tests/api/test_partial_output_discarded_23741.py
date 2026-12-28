# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A backup, snapshot or venv whose command was stopped halfway is removed, not left to pass for a whole one (#23741).

The timeout now stops the child, so its half-written output stays exactly as it was. Pruning keeps the newest
dumps and snapshots by age, so a partial one would push out a complete one; a partial venv passes the version check.
"""

import asyncio
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _code_sync_import import import_code_sync, patch_real_deployed_root  # noqa: E402

import_code_sync()  # installs the models.schemas stand-ins, so it comes before anything from api.code_sync

from api.code_sync import _pg_dump_before_migration, _recreate_venv, _snapshot_component  # noqa: E402


def _run(coro):
    """Run *coro* on a loop of its own and leave the thread's current event loop as it is."""
    return asyncio.run(coro, loop_factory=asyncio.new_event_loop)


class _Child:
    """Writes *partial* as soon as it starts, then either times out or exits with *returncode*."""

    pid = 4242

    def __init__(self, partial: Path, returncode: int | None) -> None:
        self.returncode = returncode
        partial.parent.mkdir(parents=True, exist_ok=True)
        partial.write_text("half", encoding="utf-8")

    async def communicate(self):
        if self.returncode is None:
            raise asyncio.TimeoutError
        return b"", b""

    def kill(self) -> None:
        self.returncode = -9

    async def wait(self) -> int:
        return self.returncode


def _spawns(returncode: int | None, partial_of):
    async def _spawn(*argv, **_kwargs):
        return _Child(partial_of(argv), returncode)

    return patch("asyncio.create_subprocess_exec", side_effect=_spawn)


_OUTCOMES = pytest.mark.parametrize(("returncode", "kept"), [(None, False), (1, False), (0, True)])


@_OUTCOMES
def test_only_a_complete_database_dump_is_kept(tmp_path, monkeypatch, returncode, kept):
    patch_real_deployed_root(monkeypatch, tmp_path)
    (tmp_path / ".env").write_text("AUTOBOT_DATABASE_URL=postgresql://user@localhost:5432/mydb\n", encoding="utf-8")
    backups = tmp_path / "backups"

    def dump_file(argv) -> Path:
        return Path(next(a for a in argv if a.startswith("--file=")).removeprefix("--file="))

    with patch("api.code_sync._DB_BACKUP_DIR", str(backups)), _spawns(returncode, dump_file):
        result = _run(_pg_dump_before_migration("autobot-backend", str(tmp_path), []))
    assert (result is not None, len(list(backups.iterdir()))) == (kept, int(kept))


@_OUTCOMES
def test_only_a_complete_snapshot_is_kept(tmp_path, returncode, kept):
    snapshots = tmp_path / "snapshots"
    older = snapshots / "autobot-backend_20260101T000000Z"
    older.mkdir(parents=True)
    with (
        patch("api.code_sync.get_live_dir", return_value=str(tmp_path / "deployed")),
        patch("api.code_sync._SNAPSHOT_BASE_DIR", str(snapshots)),
        _spawns(returncode, lambda argv: Path(argv[-1]) / "file"),
    ):
        result = _run(_snapshot_component("autobot-backend"))
    assert result is not None if kept else result is None
    assert older.is_dir() and len(list(snapshots.iterdir())) == 1 + kept


@_OUTCOMES
def test_only_a_complete_venv_is_kept(tmp_path, returncode, kept):
    venv = tmp_path / "venv"
    with _spawns(returncode, lambda argv: Path(argv[-1]) / "bin" / "python"):
        _run(_recreate_venv("autobot-backend", "python3", str(venv / "bin" / "pip"), []))
    assert venv.exists() is kept


@pytest.mark.parametrize("returncode", [None, 1])
def test_a_venv_directory_that_was_already_there_keeps_its_packages_but_not_the_half_built_python(tmp_path, returncode):
    installed = tmp_path / "venv" / "lib" / "package"
    installed.mkdir(parents=True)
    with _spawns(returncode, lambda argv: Path(argv[-1]) / "bin" / "python"):
        _run(_recreate_venv("autobot-backend", "python3", str(tmp_path / "venv" / "bin" / "pip"), []))
    assert installed.is_dir()
    assert not (tmp_path / "venv" / "bin" / "python").exists(), "the next run would call this venv complete"


def test_a_dump_that_cannot_be_removed_does_not_replace_the_failed_step(tmp_path, monkeypatch):
    patch_real_deployed_root(monkeypatch, tmp_path)
    (tmp_path / ".env").write_text("AUTOBOT_DATABASE_URL=postgresql://user@localhost:5432/mydb\n", encoding="utf-8")
    with (
        patch("api.code_sync._DB_BACKUP_DIR", str(tmp_path / "backups")),
        _spawns(1, lambda _argv: tmp_path / "partial"),
        patch.object(Path, "unlink", side_effect=PermissionError("read-only")),
    ):
        assert _run(_pg_dump_before_migration("autobot-backend", str(tmp_path), [])) is None
