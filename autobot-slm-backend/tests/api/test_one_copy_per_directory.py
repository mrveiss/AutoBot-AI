# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""While a copy writes a deployed directory, nothing else writes, snapshots or restarts from it (#23746)."""

import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _code_sync_import import import_code_sync  # noqa: E402

import_code_sync()  # installs the models.schemas stand-ins, so it comes before anything from api.code_sync

from api import _tree_copies, code_sync  # noqa: E402

#: conftest.py blocks the spawn while a test runs, and stubs the snapshot: the real ones are taken at import.
_REAL_SUBPROCESS_EXEC = asyncio.create_subprocess_exec
_REAL_SNAPSHOT = code_sync._snapshot_component

#: Writes ``marker`` when the file ``go`` appears; a copy that its test lets finish.
_CHILD = """
import pathlib, sys, time
while not pathlib.Path(sys.argv[1]).exists():
    time.sleep(0.01)
sys.exit(int(sys.argv[2]))
"""


@pytest.fixture(autouse=True)
def real_children_and_plain_paths(monkeypatch, tmp_path):
    monkeypatch.setattr(asyncio, "create_subprocess_exec", _REAL_SUBPROCESS_EXEC)
    monkeypatch.setattr(_tree_copies, "_COPIES", {})
    monkeypatch.setattr(_tree_copies, "get_release_component_dir", lambda component: tmp_path / component)


def _run(coro):
    return asyncio.run(coro, loop_factory=asyncio.new_event_loop)


async def _start_copy(tmp_path: Path, component: str, returncode: int = 0) -> Path:
    """Leave a copy into *component*'s directory running past its limit; the file that lets it end."""
    go = tmp_path / f"{component}.go"
    cmd = [sys.executable, "-c", _CHILD, str(go), str(returncode)]
    with pytest.raises(asyncio.TimeoutError):
        await _tree_copies.copy_tree(cmd, tmp_path / component, f"rsync of {component}", timeout=0.05)
    return go


async def _drain() -> None:
    """Let every copy a test released end inside its loop."""
    await _tree_copies.end_running_copies(None, [])


def test_a_second_sync_into_the_directory_is_refused_and_says_why(tmp_path):
    async def scenario():
        go = await _start_copy(tmp_path, "autobot-backend")
        refused = await code_sync._rsync_component_local(
            "/src", "autobot-backend", [], source_dir="/src/x", dest_dir=str(tmp_path / "autobot-backend")
        )
        other = _tree_copies.copy_in_progress(tmp_path / "autobot-frontend")
        go.touch()
        await _drain()
        return refused, other, _tree_copies.copy_in_progress(tmp_path / "autobot-backend")

    (ok, message), other, afterwards = _run(scenario())
    assert ok is False and "rsync of autobot-backend is still writing this directory" in message
    assert other is None and afterwards is None


def test_a_snapshot_of_a_directory_being_written_is_not_taken(tmp_path, monkeypatch):
    monkeypatch.setattr(code_sync, "get_live_dir", lambda component: tmp_path / component)
    monkeypatch.setattr(code_sync, "_SNAPSHOT_BASE_DIR", str(tmp_path / "snapshots"))

    async def scenario():
        go = await _start_copy(tmp_path, "autobot-backend")
        snapshot = await _REAL_SNAPSHOT("autobot-backend")
        go.touch()
        await _drain()
        return snapshot

    assert _run(scenario()) is None
    assert not (tmp_path / "snapshots").exists()


@pytest.mark.parametrize(
    ("returncode", "said"), [(0, "ended; files copied completely"), (23, _tree_copies.NOT_COMPLETE)]
)
def test_a_restart_waits_for_a_restore_that_ends_after_its_limit(tmp_path, returncode, said):
    steps: list[str] = []

    async def scenario():
        go = await _start_copy(tmp_path, "autobot-backend", returncode)
        restart = asyncio.ensure_future(
            _tree_copies.end_copies_before_restart("autobot-backend", restarts_us=False, steps=steps)
        )
        while not steps:
            await asyncio.sleep(0)
        waited = not restart.done()
        go.touch()
        await restart
        return waited

    assert _run(scenario()) is True
    assert "waiting for rsync of autobot-backend" in steps[0] and said in steps[-1]


def test_a_copy_that_never_ends_is_stopped_and_the_directory_called_incomplete(tmp_path, monkeypatch):
    monkeypatch.setattr(_tree_copies, "COPY_WAIT_S", 0.05)
    steps: list[str] = []

    async def scenario():
        await _start_copy(tmp_path, "autobot-backend")
        (copy,) = _tree_copies._COPIES.values()
        await _tree_copies.end_copies_before_restart("autobot-backend", restarts_us=False, steps=steps)
        return copy.proc.returncode

    assert _run(scenario()) not in (None, 0)
    assert "stopped after" in steps[-1] and _tree_copies.NOT_COMPLETE in steps[-1]
    assert _tree_copies._COPIES == {}


@pytest.mark.parametrize(
    ("component", "restarts_us", "waits"),
    [
        ("autobot-frontend", False, False),
        ("autobot-frontend", True, True),  # systemd would stop the copy together with this process
        (None, True, True),
    ],
)
def test_only_our_own_restart_waits_for_another_components_copy(tmp_path, component, restarts_us, waits):
    steps: list[str] = []

    async def scenario():
        go = await _start_copy(tmp_path, "autobot-backend")
        if waits:
            go.touch()
        await _tree_copies.end_copies_before_restart(component, restarts_us, steps)
        go.touch()
        await _drain()

    _run(scenario())
    assert bool(steps) is waits


def test_every_component_restart_goes_through_the_wait(monkeypatch):
    """The real restart function: the wait comes before the first ``systemctl``."""
    order: list[str] = []

    async def wait(component, restarts_us, steps):
        order.append(f"wait:{component}:{restarts_us}")

    async def spawn(*cmd, **_kwargs):
        order.append("restart")
        return AsyncMock(returncode=0, communicate=AsyncMock(return_value=(b"", b"")))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    with (
        patch.object(code_sync, "end_copies_before_restart", wait),
        patch.object(code_sync, "record_backend_start", AsyncMock()),
    ):
        _run(code_sync._restart_component_services("autobot-frontend", [], services=["nginx"]))
    assert order == ["wait:autobot-frontend:False", "restart"]


def test_a_copy_that_cannot_start_does_not_keep_the_directory(tmp_path):
    with pytest.raises(FileNotFoundError):
        _run(_tree_copies.copy_tree([str(tmp_path / "missing")], tmp_path / "x", "rsync of x", timeout=1))
    assert _tree_copies.copy_in_progress(tmp_path / "x") is None


def test_a_transfer_from_another_machine_has_a_limit_of_its_own():
    seen: list = []

    async def copy(cmd, tree, what, *, timeout):
        seen.extend(cmd)
        return 0, b""

    with patch.object(code_sync, "copy_tree", copy):
        assert _run(code_sync._rsync_component("user", "node", "/src", "autobot-backend", [], "/key")) == (True, "")
    assert f"--timeout={_tree_copies.COPY_STALL_S}" in seen
    assert f"ConnectTimeout={_tree_copies.COPY_STALL_S}" in seen[seen.index("-e") + 1]
