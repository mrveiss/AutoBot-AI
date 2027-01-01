# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""A backup's checksum is worked out without blocking the event loop (#24267)."""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import os
import threading
from pathlib import Path

import pytest

PAYLOAD = b"dump" * 5000


class _GatedPath:
    """A path whose first question is answered only once the event loop has run something else."""

    def __init__(self, real: Path):
        self.real = real
        self.gate = threading.Event()
        self.loop_ran = False

    def exists(self) -> bool:
        self.loop_ran = self.gate.wait(timeout=5)
        return True

    def __fspath__(self) -> str:
        return os.fspath(self.real)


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


async def test_the_loop_keeps_running_while_the_file_is_hashed(checksum, stored):
    path = _GatedPath(stored)
    asyncio.get_running_loop().call_soon(path.gate.set)

    digest = await checksum(path)

    assert path.loop_ran, "the event loop was blocked while the checksum was worked out"
    assert digest == hashlib.sha256(PAYLOAD).hexdigest()


async def test_a_file_that_disappears_meanwhile_gives_no_checksum(checksum, stored):
    path = _GatedPath(stored)

    def _remove_then_answer():
        stored.unlink()
        path.gate.set()

    asyncio.get_running_loop().call_soon(_remove_then_answer)

    assert await checksum(path) is None


async def test_a_missing_file_gives_no_checksum(checksum, tmp_path):
    assert await checksum(tmp_path / "never.rdb") is None
