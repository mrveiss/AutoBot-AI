# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What waits, what is refused, and who is asked, when a copy and a restart meet in one directory (#23746)."""

import ast
import asyncio
import contextlib
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_one_copy_per_directory import (  # noqa: E402,F401  (the autouse fixture is used by being here)
    _action_guard,
    _drain,
    _Refused,
    _restart,
    _run,
    _start_copy,
    nothing_in_use_and_plain_paths,
)

from api import _tree_copies, code_sync  # noqa: E402
from autobot_shared.subprocess_reap import kill_and_reap  # noqa: E402
from services import slm_locale_inputs  # noqa: E402

#: conftest.py stubs the rollback while a test runs: the real one is taken at import.
_REAL_ROLLBACK = code_sync._rollback_component

#: Ends at once and leaves a child that holds its output open, as an ssh on a dead connection does.
_LEAVES_A_CHILD = """
import subprocess, sys
subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
"""


async def _until(condition) -> None:
    while not condition():
        await asyncio.sleep(0)


def test_a_copy_waits_for_a_restart_and_then_runs(tmp_path):
    tree, done = tmp_path / "autobot-backend", asyncio.Event()

    async def restart():
        async with _tree_copies.restart_window(["autobot-backend"], False, [], ["unit-a"]):
            await done.wait()

    async def scenario():
        restarting = asyncio.ensure_future(restart())
        await _until(lambda: _tree_copies._IN_USE)
        copy = asyncio.ensure_future(_tree_copies.copy_tree([sys.executable, "-c", ""], tree, "rsync", timeout=20))
        for _ in range(10):
            await asyncio.sleep(0)
        waited = not copy.done() and len(_tree_copies._IN_USE) == 1
        done.set()
        await restarting
        return waited, await copy

    assert _run(scenario()) == (True, (0, b""))


def test_a_copy_does_not_wait_for_a_restart_without_end(tmp_path, monkeypatch):
    monkeypatch.setattr(_tree_copies, "COPY_WAIT_S", 0.05)

    async def scenario():
        async with _tree_copies.restart_window(["autobot-backend"], False, []):
            with pytest.raises(_tree_copies.CopyInProgress, match="a restart of its services is still using"):
                await _tree_copies.copy_tree(["x"], tmp_path / "autobot-backend", "rsync", timeout=1)

    _run(scenario())


def test_stopping_a_copy_also_ends_the_child_that_outlived_it(tmp_path, monkeypatch):
    monkeypatch.setattr(_tree_copies, "COPY_WAIT_S", 0.05)
    steps: list[str] = []

    async def scenario():
        cmd = [sys.executable, "-c", _LEAVES_A_CHILD]
        with pytest.raises(asyncio.TimeoutError):
            await _tree_copies.copy_tree(cmd, tmp_path / "autobot-backend", "rsync", timeout=1)
        await _restart(["autobot-backend"], False, steps)

    _run(scenario())
    assert "stopped after" in steps[-1]
    assert _tree_copies._IN_USE == []


def test_a_snapshot_that_cannot_be_ended_keeps_its_directory(tmp_path, monkeypatch):
    ended = asyncio.Event()
    child = SimpleNamespace(returncode=None, wait=ended.wait)
    monkeypatch.setattr(_tree_copies, "communicate_or_kill", AsyncMock(side_effect=asyncio.TimeoutError))

    async def scenario():
        with patch.object(asyncio, "create_subprocess_exec", AsyncMock(return_value=child)):
            with pytest.raises(asyncio.TimeoutError):
                await _tree_copies.copy_tree(["x"], tmp_path / "x", "a snapshot", timeout=1, runs_on=False)
        during = _tree_copies.copy_in_progress(tmp_path / "x")
        ended.set()
        await _until(lambda: not _tree_copies._IN_USE)
        return during

    assert "a snapshot is still using" in _run(scenario())


@pytest.mark.parametrize("survives", [True, False])
def test_a_window_stays_taken_while_a_killed_child_lives(tmp_path, survives):
    ended = asyncio.Event()
    child = SimpleNamespace(pid=4242, returncode=None, wait=ended.wait)
    child.kill = lambda: None if survives else (setattr(child, "returncode", -9), ended.set())

    async def scenario():
        async with _tree_copies.copy_window([tmp_path / "x"], "a role sync"):
            await kill_and_reap(child, grace=0.01)
        after = _tree_copies.copy_in_progress(tmp_path / "x")
        ended.set()
        await _until(lambda: not _tree_copies._IN_USE)
        return after is not None

    assert _run(scenario()) is survives


# --- a service action that somebody asks for ------------------------------------------------------------------------


def test_a_stop_is_refused_while_the_same_unit_restarts(monkeypatch):
    guard = _action_guard(monkeypatch)
    with guard("here", "restart", ["unit-a"]):
        with guard("here", "stop", ["unit-b"]), guard("elsewhere", "stop", ["unit-a"]):
            pass
        with pytest.raises(_Refused, match="the restart of unit-a"), guard("here", "stop", ["unit-a"]):
            raise AssertionError("the restart would have started the unit again")


@pytest.mark.parametrize(
    ("units", "unknown", "refused"),
    [
        (["unit-a"], ["autobot-backend"], True),
        (["unit-a", "unit-b"], ["autobot-backend"], True),
        (["unit-b"], ["autobot-backend"], False),
        (["unit-a"], [], False),
    ],
    ids=["unnamed", "unnamed-beside-a-named-one", "named", "no-unknown-component"],
)
def test_a_unit_nothing_names_counts_as_one_of_a_component_with_unknown_units(
    tmp_path, monkeypatch, units, unknown, refused
):
    _action_guard(monkeypatch)
    registered: list = []
    monkeypatch.setattr(_tree_copies, "guard_service_actions_with", registered.append)
    _tree_copies.refuse_actions_during_copies({"other": ["unit-b"]}, ("own-unit",), unknown)

    async def scenario():
        go = await _start_copy(tmp_path, "autobot-backend")
        try:
            with (
                pytest.raises(_Refused) if refused else contextlib.nullcontext(),
                registered[0]("here", "restart", units),
            ):
                pass
        finally:
            go.touch()
            await _drain()

    _run(scenario())


@pytest.mark.parametrize(
    ("own", "host", "expected"),
    [
        ({"127.0.0.1", "192.0.2.7"}, "192.0.2.7", True),
        ({"127.0.0.1", "192.0.2.7"}, "192.0.2.8", False),
        ({"127.0.0.1", "192.0.2.7"}, "127.0.1.1", True),
        ({"127.0.0.1", "localhost"}, "192.0.2.8", True),
    ],
    ids=["own", "another", "loopback", "own-addresses-unreadable"],
)
def test_an_address_is_compared_without_asking_the_system_again(monkeypatch, own, host, expected):
    def ask(_host):
        raise AssertionError("this runs a command on the event loop")

    monkeypatch.setattr(_tree_copies, "get_local_ips", lambda: own)
    monkeypatch.setattr(_tree_copies, "is_local_ip", ask)
    assert _tree_copies._is_this_machine(host) is expected


def test_code_sync_registers_the_guard_with_its_own_tables():
    tree = ast.parse(Path(code_sync.__file__).read_text(encoding="utf-8"))
    calls = [node.value for node in tree.body if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)]
    (call,) = [c for c in calls if getattr(c.func, "id", "") == "refuse_actions_during_copies"]
    names = [arg.id for arg in call.args if isinstance(arg, ast.Name)]
    assert names == ["_COMPONENT_SERVICES", "_COMPONENT_UNIT_GAPS"]
    assert "_SELF_SERVICE_NAME" in ast.dump(call.args[1])


# --- the copies that other modules make -----------------------------------------------------------------------------


def test_the_locale_inputs_are_not_copied_into_a_directory_in_use(tmp_path, monkeypatch):
    copy = AsyncMock(return_value=(0, b""))
    monkeypatch.setattr(slm_locale_inputs, "FLEET_INSTALL_ROOT", str(tmp_path))
    monkeypatch.setattr(slm_locale_inputs, "read_slm_locale_inputs", lambda: ("autobot_shared/x.py", "scripts/y.py"))
    monkeypatch.setattr(slm_locale_inputs, "_run_rsync", copy)

    async def scenario():
        go = await _start_copy(tmp_path, "autobot_shared")
        refused = await slm_locale_inputs.sync_slm_locale_inputs("/src", "u", "h", None)
        copied = copy.await_count
        go.touch()
        await _drain()
        return refused, copied, await slm_locale_inputs.sync_slm_locale_inputs("/src", "u", "h", None)

    assert _run(scenario()) == (False, 0, True)


@pytest.mark.parametrize("restored", [True, False])
def test_a_rollback_says_whether_it_restored_the_files(monkeypatch, restored):
    monkeypatch.setitem(_REAL_ROLLBACK.__globals__, "_restore_component_snapshot", AsyncMock(return_value=restored))
    monkeypatch.setattr(code_sync, "_restart_component_services", AsyncMock())
    assert _run(_REAL_ROLLBACK("autobot-backend", "/snap", [])) is restored
    assert _run(_REAL_ROLLBACK("autobot-backend", None, [])) is False


@pytest.mark.parametrize("restored", [True, False])
def test_the_steps_claim_a_rollback_only_when_it_happened(monkeypatch, restored):
    steps: list[str] = []
    for name, answer in (
        ("_build_npm_frontend_for_component", True),
        ("_restart_component_services", None),
        ("_wait_component_healthy", False),
        ("_rollback_component", restored),
    ):
        monkeypatch.setattr(code_sync, name, AsyncMock(return_value=answer))
    assert _run(code_sync._run_post_sync_frontend_branch("autobot-frontend", "/snap", steps, True)) is False
    assert any("rolled back to last-known-good" in step for step in steps) is restored
