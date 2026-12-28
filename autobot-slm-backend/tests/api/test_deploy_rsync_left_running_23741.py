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

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _code_sync_import import import_code_sync  # noqa: E402

import_code_sync()  # installs the models.schemas stand-ins, so it comes before anything from api.code_sync

from api import _tree_copies  # noqa: E402
from api._tree_copies import communicate_or_leave_running  # noqa: E402
from api.code_sync import _rsync_component, _rsync_component_local  # noqa: E402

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


def _run(coro):
    """Run *coro* on a loop of its own and leave the thread's current event loop as it is."""
    return asyncio.run(coro, loop_factory=asyncio.new_event_loop)


async def _spawn_child(marker: Path) -> asyncio.subprocess.Process:
    pipe = asyncio.subprocess.PIPE
    return await _REAL_SUBPROCESS_EXEC(sys.executable, "-c", _CHILD, str(marker), stdin=pipe, stdout=pipe)


def test_the_child_runs_to_its_end_and_its_output_is_still_read(tmp_path):
    marker = tmp_path / "marker"

    async def scenario() -> tuple[int, bytes]:
        proc = await _spawn_child(marker)
        earlier = set(_tree_copies._READING)
        stdin, proc.stdin = proc.stdin, None  # communicate() would close it, and the child waits for that
        with pytest.raises(asyncio.TimeoutError):
            await communicate_or_leave_running(proc, "test", timeout=0.05)
        assert proc.returncode is None and not marker.exists()
        (reading,) = _tree_copies._READING - earlier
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


_FAILING_CHILD = "import sys; sys.stdin.read(); print('x' * 9000 + 'disk full'); sys.exit(23)"


def test_a_late_failure_is_logged_with_the_end_of_its_output():
    async def scenario() -> None:
        pipe = asyncio.subprocess.PIPE
        proc = await _REAL_SUBPROCESS_EXEC(sys.executable, "-c", _FAILING_CHILD, stdin=pipe, stdout=pipe)
        earlier = set(_tree_copies._READING)
        stdin, proc.stdin = proc.stdin, None
        with pytest.raises(asyncio.TimeoutError):
            await communicate_or_leave_running(proc, "rsync of x", timeout=0.05)
        (reading,) = _tree_copies._READING - earlier
        stdin.close()
        await asyncio.wait_for(reading, timeout=30)

    with patch.object(_tree_copies, "logger") as logger:
        _run(scenario())
    (_text, what, returncode, tail), _ = logger.error.call_args
    assert (what, returncode) == ("rsync of x", 23)
    assert tail.strip().endswith("disk full") and len(tail) == _tree_copies._LATE_OUTPUT_TAIL


def test_an_end_in_the_same_step_as_the_timeout_is_logged_once():
    async def finish_then_time_out(waited, timeout):
        await waited
        raise asyncio.TimeoutError

    proc = AsyncMock(returncode=12)
    proc.communicate.return_value = (b"connection lost", None)
    with (
        patch.object(_tree_copies, "logger") as logger,
        patch("asyncio.wait_for", finish_then_time_out),
        pytest.raises(asyncio.TimeoutError),
    ):
        _run(communicate_or_leave_running(proc, "rsync of x", timeout=1))
    logger.error.assert_called_once()
    assert logger.error.call_args.args[1:] == ("rsync of x", 12, "connection lost")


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
        patch("api._tree_copies.communicate_or_leave_running", wait),
        patch("api._tree_copies._COPIES", {}),  # the stand-in never ends, so its entry must not outlive the test
    ):
        ok, message = _run(sync())
    assert wait.await_count == 1
    assert ok is False and message.endswith("timed out for autobot-backend; still running")
