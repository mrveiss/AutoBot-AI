# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""A backup's checksum is worked out without blocking the event loop (#24267)."""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import threading
from pathlib import Path

import pytest

from services import backup_checksum

PAYLOAD = b"dump" * 5000


class _GatedFile:
    """An open file whose every read is answered only once the event loop has run something else."""

    def __init__(self, real, gate: threading.Event, loop_ran: list[bool], error: OSError | None):
        self._real, self._gate, self._loop_ran, self._error = real, gate, loop_ran, error

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self._real.close()

    def read(self, size: int = -1) -> bytes:
        self._loop_ran.append(self._gate.wait(timeout=5))
        if self._error:
            raise self._error
        return self._real.read(size)


@pytest.fixture()
def hold_reads(monkeypatch):
    """Hold up the reads of the file, not the question whether it exists: only the reads take long.

    Returns a function that sets this up; what it returns gets one entry a read, True when the loop ran meanwhile.
    """

    def _hold(error: OSError | None = None) -> list[bool]:
        gate, loop_ran = threading.Event(), []
        monkeypatch.setattr(
            backup_checksum,
            "open",
            lambda path, _mode: _GatedFile(open(path, "rb"), gate, loop_ran, error),
            raising=False,
        )
        asyncio.get_running_loop().call_soon(gate.set)
        return loop_ran

    return _hold


@pytest.fixture()
def checksum():
    """``BackupService``'s own checksum, from services/backup.py loaded by path (the harness stubs the module)."""
    source = Path(__file__).resolve().parents[1] / "services" / "backup.py"
    spec = importlib.util.spec_from_file_location("_real_slm_backup_24267", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.BackupService.__new__(module.BackupService)._calculate_checksum


@pytest.fixture()
def stored(tmp_path) -> Path:
    path = tmp_path / "bk.rdb"
    path.write_bytes(PAYLOAD)
    return path


async def test_the_loop_keeps_running_while_the_file_is_read(checksum, stored, hold_reads):
    loop_ran = hold_reads()

    digest = await checksum(stored)

    assert loop_ran and all(loop_ran), "the event loop was blocked while the file was read"
    assert digest == hashlib.sha256(PAYLOAD).hexdigest()


async def test_a_file_that_can_no_longer_be_read_gives_no_checksum(checksum, stored, hold_reads):
    loop_ran = hold_reads(error=OSError("the disk is gone"))

    assert await checksum(stored) is None
    assert loop_ran == [True], "the read was not reached, or blocked the event loop"


async def test_a_missing_file_gives_no_checksum(checksum, tmp_path):
    assert await checksum(tmp_path / "never.rdb") is None
