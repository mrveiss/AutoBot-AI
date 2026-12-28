# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""While a copy writes a deployed directory, nothing else writes, snapshots or restarts from it (#23746)."""

import asyncio
import contextlib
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
    monkeypatch.setattr(_tree_copies, "_IN_USE", {})
    monkeypatch.setattr(_tree_copies, "get_release_component_dir", lambda component: tmp_path / component)


#: Only ends a hang; no assertion depends on how long a scenario takes.
_HANG_GUARD = 30


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, _HANG_GUARD), loop_factory=asyncio.new_event_loop)


async def _restart(components, restarts_us: bool, steps: list) -> None:
    async with _tree_copies.restart_window(components, restarts_us, steps):
        pass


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
    assert ok is False and "rsync of autobot-backend is still using this directory" in message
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
    assert list((tmp_path / "snapshots").iterdir()) == []


def test_no_copy_starts_while_a_snapshot_reads_the_directory_and_it_ends_at_its_limit(tmp_path):
    tree = tmp_path / "autobot-backend"
    cmd = [sys.executable, "-c", _CHILD, str(tmp_path / "never"), "0"]

    async def scenario():
        snapshot = asyncio.ensure_future(_tree_copies.copy_tree(cmd, tree, "a snapshot", timeout=0.2, runs_on=False))
        await asyncio.sleep(0)
        with pytest.raises(_tree_copies.CopyInProgress, match="a snapshot is still using"):
            await _tree_copies.copy_tree(cmd, tree, "rsync", timeout=1)
        with pytest.raises(asyncio.TimeoutError):
            await snapshot
        return _tree_copies.copy_in_progress(tree)

    assert _run(scenario()) is None, "a snapshot is stopped at its limit, not left running"


@pytest.mark.parametrize(
    ("restarts_us", "free"), [(False, ["autobot-frontend"]), (True, [])], ids=["others", "ourselves"]
)
def test_no_copy_starts_during_a_restart(tmp_path, restarts_us, free):
    async def scenario():
        async with _tree_copies.restart_window(["autobot-backend"], restarts_us, []):
            names = ("autobot-backend", "autobot_shared", "autobot-frontend")
            during = [name for name in names if _tree_copies.copy_in_progress(tmp_path / name) is None]
        return during, _tree_copies._IN_USE

    assert _run(scenario()) == (free, {})


def test_a_copy_that_cannot_be_stopped_keeps_its_directory(tmp_path, monkeypatch):
    monkeypatch.setattr(_tree_copies, "COPY_WAIT_S", 0.05)
    monkeypatch.setattr(_tree_copies, "GRACE_SECONDS", 0.05)
    monkeypatch.setattr(_tree_copies, "kill_and_reap", AsyncMock())
    steps: list[str] = []

    async def scenario():
        go = await _start_copy(tmp_path, "autobot-backend")
        await _tree_copies.end_running_copies([tmp_path / "autobot-backend"], steps)
        refused = _tree_copies.copy_in_progress(tmp_path / "autobot-backend")
        go.touch()
        (use,) = _tree_copies._IN_USE.values()
        await use.ended.wait()
        return refused

    assert _run(scenario()) is not None
    assert "could not be stopped" in steps[-1] and _tree_copies.NOT_COMPLETE in steps[-1]


def test_a_copy_whose_output_is_lost_keeps_its_directory_until_it_ends(tmp_path):
    ended = asyncio.Event()

    class Child:
        returncode = None

        async def communicate(self):
            raise OSError("pipe")

        async def wait(self):
            await ended.wait()

    async def scenario():
        with patch.object(asyncio, "create_subprocess_exec", AsyncMock(return_value=Child())):
            copy = asyncio.ensure_future(_tree_copies.copy_tree(["x"], tmp_path / "x", "rsync", timeout=_HANG_GUARD))
            for _ in range(10):
                await asyncio.sleep(0)
            during = _tree_copies.copy_in_progress(tmp_path / "x")
            ended.set()
            with pytest.raises(OSError):
                await copy
        return during, _tree_copies.copy_in_progress(tmp_path / "x")

    during, afterwards = _run(scenario())
    assert during is not None and afterwards is None


@pytest.mark.parametrize(
    ("returncode", "said"), [(0, "ended; files copied completely"), (23, _tree_copies.NOT_COMPLETE)]
)
def test_a_restart_waits_for_a_restore_that_ends_after_its_limit(tmp_path, returncode, said):
    steps: list[str] = []

    async def scenario():
        go = await _start_copy(tmp_path, "autobot-backend", returncode)
        restart = asyncio.ensure_future(_restart(["autobot-backend"], False, steps))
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
        (copy,) = _tree_copies._IN_USE.values()
        await _restart(["autobot-backend"], False, steps)
        return copy.proc.returncode

    assert _run(scenario()) not in (None, 0)
    assert "stopped after" in steps[-1] and _tree_copies.NOT_COMPLETE in steps[-1]
    assert _tree_copies._IN_USE == {}


@pytest.mark.parametrize(
    ("components", "restarts_us", "waits"),
    [
        (["autobot-frontend"], False, False),
        (["autobot-frontend"], True, True),  # systemd would stop the copy together with this process
        ((), True, True),
    ],
)
def test_only_our_own_restart_waits_for_another_components_copy(tmp_path, components, restarts_us, waits):
    steps: list[str] = []

    async def scenario():
        go = await _start_copy(tmp_path, "autobot-backend")
        if waits:
            go.touch()
        await _restart(components, restarts_us, steps)
        go.touch()
        await _drain()

    _run(scenario())
    assert bool(steps) is waits


def test_every_component_restart_goes_through_the_wait(monkeypatch):
    """The real restart function: the wait comes before the first ``systemctl``, for each unit's own directory."""
    order: list[str] = []

    @contextlib.asynccontextmanager
    async def window(components, restarts_us, steps):
        order.append(f"wait:{sorted(set(components))}:{restarts_us}")
        yield
        order.append("over")

    async def spawn(*cmd, **_kwargs):
        order.append("restart")
        return AsyncMock(returncode=0, communicate=AsyncMock(return_value=(b"", b"")))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    with (
        patch.object(code_sync, "restart_window", window),
        patch.object(code_sync, "_COMPONENT_SERVICES", {"autobot-backend": ["unit-a"], "other": ["unit-b"]}),
        patch.object(code_sync, "record_backend_start", AsyncMock()),
    ):
        _run(code_sync._restart_component_services("autobot_shared", [], services=["unit-a"]))
    assert order == ["wait:['autobot-backend', 'autobot_shared']:False", "restart", "over"]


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
