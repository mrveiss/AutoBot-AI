# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A deploy rsync that outlasts its timeout completes; stopped halfway it would leave a mixed release tree (#23741)."""

import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from ._code_sync_import import import_code_sync

import_code_sync()  # installs the models.schemas stand-ins, so it comes before anything from api.code_sync

from api import _rsync_paths  # noqa: E402
from api._rsync_paths import communicate_or_leave_running  # noqa: E402
from api.code_sync import _rsync_component, _rsync_component_local  # noqa: E402

from .test_code_sync_deploy_bugs import _run  # noqa: E402

#: conftest.py blocks the spawn while a test runs, so the real one is captured at import (as in #13851's test).
_REAL_SUBPROCESS_EXEC = asyncio.create_subprocess_exec

#: Waits for its input to close, writes more than a pipe and its reader hold, then says it got to the end.
_CHILD = """
import pathlib, sys
sys.stdin.read()
sys.stdout.write("x" * 1_000_000)
sys.stdout.flush()
pathlib.Path(sys.argv[1]).write_text("done")
"""


async def _spawn_child(marker: Path) -> asyncio.subprocess.Process:
    pipe = asyncio.subprocess.PIPE
    return await _REAL_SUBPROCESS_EXEC(sys.executable, "-c", _CHILD, str(marker), stdin=pipe, stdout=pipe)


def test_the_child_runs_to_its_end_and_its_output_is_still_read(tmp_path):
    marker = tmp_path / "marker"

    async def scenario() -> tuple[int, bytes]:
        proc = await _spawn_child(marker)
        earlier = set(_rsync_paths._READING)
        stdin, proc.stdin = proc.stdin, None  # communicate() would close it, and the child waits for that
        with pytest.raises(asyncio.TimeoutError):
            await communicate_or_leave_running(proc, "test", timeout=0.05)
        assert proc.returncode is None and not marker.exists()
        (reading,) = _rsync_paths._READING - earlier
        stdin.close()
        stdout, _ = await asyncio.wait_for(reading, timeout=30)
        return proc.returncode, stdout

    assert _run(scenario()) == (0, b"x" * 1_000_000)
    assert marker.read_text(encoding="utf-8") == "done"


def test_a_child_that_ends_in_time_returns_its_output(tmp_path):
    async def scenario() -> bytes:
        proc = await _spawn_child(tmp_path / "marker")
        proc.stdin.close()
        return await communicate_or_leave_running(proc, "test", timeout=30)

    assert _run(scenario()) == b"x" * 1_000_000


@pytest.mark.parametrize(
    "sync",
    [
        lambda: _rsync_component_local("/src", "autobot-backend", []),
        lambda: _rsync_component("user", "node", "/src", "autobot-backend", [], "/key"),
    ],
    ids=["local", "remote"],
)
def test_both_deploy_syncs_wait_this_way_and_say_the_copy_goes_on(sync):
    wait = AsyncMock(side_effect=asyncio.TimeoutError)
    with (
        patch("asyncio.create_subprocess_exec", AsyncMock()),
        patch("api.code_sync.communicate_or_leave_running", wait),
    ):
        ok, message = _run(sync())
    assert wait.await_count == 1
    assert ok is False and message.endswith("timed out for autobot-backend; still running")
