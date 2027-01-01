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
def nothing_in_use_and_plain_paths(monkeypatch, tmp_path):
    monkeypatch.setattr(_tree_copies, "_IN_USE", [])
    monkeypatch.setattr(_tree_copies, "get_release_component_dir", lambda component: tmp_path / component)


#: Only ends a hang; no assertion depends on how long a scenario takes.
_HANG_GUARD = 30


def _run(coro):
    """Run *coro* with real children, unless the test has a stand-in: conftest.py blocks them after every fixture."""
    spawn = asyncio.create_subprocess_exec
    if getattr(spawn, "__name__", "") == "_blocked_subprocess_exec":
        spawn = _REAL_SUBPROCESS_EXEC
    with patch.object(asyncio, "create_subprocess_exec", spawn):
        return asyncio.run(asyncio.wait_for(coro, _HANG_GUARD), loop_factory=asyncio.new_event_loop)


async def _restart(components, restarts_us: bool, steps: list, units=()) -> None:
    async with _tree_copies.restart_window(components, restarts_us, steps, units):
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

    assert _run(scenario()) == (free, [])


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
        (use,) = _tree_copies._IN_USE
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
        (copy,) = _tree_copies._IN_USE
        await _restart(["autobot-backend"], False, steps)
        return copy.proc.returncode

    assert _run(scenario()) not in (None, 0)
    assert "stopped after" in steps[-1] and _tree_copies.NOT_COMPLETE in steps[-1]
    assert _tree_copies._IN_USE == []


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
    async def window(components, restarts_us, steps, units):
        order.append(f"wait:{sorted(set(components))}:{restarts_us}:{units}")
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
    assert order == ["wait:['autobot-backend', 'autobot_shared']:False:['unit-a']", "restart", "over"]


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


# --- a start or restart that somebody asks for ----------------------------------------------------------------------

_UNITS = {
    "autobot-backend": ["unit-a"],
    "autobot-slm-backend": ["own-unit"],
    "autobot-frontend": ["nginx"],
    "autobot-npu-worker": ["unit-b"],
    "autobot_shared": ["unit-a", "unit-b", "own-unit"],
}


class _Refused(RuntimeError):
    """Stands in for ``ServiceActionRefused``: this directory's conftest stubs its module."""


def _action_guard(monkeypatch):
    """The guard that ``refuse_actions_during_copies`` registers with the restart executor."""
    registered: list = []
    monkeypatch.setattr(_tree_copies, "guard_service_actions_with", registered.append)
    monkeypatch.setattr(_tree_copies, "ServiceActionRefused", _Refused)
    monkeypatch.setattr(_tree_copies, "is_local_ip", lambda host: host == "here")
    monkeypatch.setattr(_tree_copies, "get_local_ips", lambda: {"overlay", "192.0.2.7"})
    _tree_copies.refuse_actions_during_copies(_UNITS, ("own-unit", "own-alias"))
    (guard,) = registered
    return guard


@pytest.mark.parametrize(
    ("host", "action", "unit", "refused"),
    [
        ("here", "restart", "unit-a", True),
        ("here", "start", "unit-a.service", True),
        ("overlay", "restart", "unit-a", True),  # an address of this machine that ``is_local_ip`` leaves out
        ("here", "restart", "own-alias", True),
        (None, "restart", "unit-a", True),  # not known which machine it is
        ("elsewhere", "restart", "unit-a", False),
        ("here", "stop", "unit-a", False),
        ("here", "status", "unit-a", False),
        ("here", "restart", "nginx", False),  # runs from another directory
        ("here", "restart", "own-unit", True),  # ends this process, and with it every copy
        ("here", "stop", "own-unit", True),
        ("elsewhere", "restart", "own-unit", False),
    ],
)
def test_an_asked_for_restart_that_would_meet_a_copy_is_refused(tmp_path, monkeypatch, host, action, unit, refused):
    guard = _action_guard(monkeypatch)

    async def scenario():
        go = await _start_copy(tmp_path, "autobot-backend")
        try:
            with guard(host, action, [unit]):
                return None
        except _Refused as why:
            return str(why)
        finally:
            go.touch()
            await _drain()

    said = _run(scenario())
    assert (said is not None) is refused
    if refused:
        assert "rsync of autobot-backend is still running" in said
    with guard(host, action, [unit]):
        pass  # contrast: nothing is refused once the copy has ended


@pytest.mark.parametrize(
    ("action", "unit", "held"),
    [
        ("restart", "unit-a", ["autobot-backend"]),
        ("restart", "own-unit", ["autobot-backend", "autobot-frontend"]),
        ("stop", "unit-a", []),
    ],
)
def test_no_copy_starts_while_an_asked_for_action_runs(tmp_path, monkeypatch, action, unit, held):
    guard = _action_guard(monkeypatch)
    with guard("here", action, [unit]):
        names = ("autobot-backend", "autobot-frontend")
        assert [name for name in names if _tree_copies.copy_in_progress(tmp_path / name)] == held
    assert _tree_copies._IN_USE == []


def test_a_snapshot_stops_only_what_would_end_it(tmp_path, monkeypatch):
    guard = _action_guard(monkeypatch)
    cmd = [sys.executable, "-c", _CHILD, str(tmp_path / "go"), "0"]

    async def scenario():
        tree = tmp_path / "autobot-backend"
        snapshot = asyncio.ensure_future(_tree_copies.copy_tree(cmd, tree, "a snapshot", timeout=20, runs_on=False))
        await asyncio.sleep(0)
        with guard("here", "restart", ["unit-a"]):
            pass
        with pytest.raises(_Refused), guard("here", "restart", ["own-unit"]):
            raise AssertionError("a restart of ourselves was allowed")
        with guard("here", "restart", ["unit-a"]):
            (tmp_path / "go").touch()
            await snapshot
            return _tree_copies.copy_in_progress(tree)

    assert "the restart of unit-a" in _run(scenario()), "the restart keeps the directory after the snapshot has ended"


def test_only_a_second_action_on_the_same_unit_is_refused(tmp_path, monkeypatch):
    guard = _action_guard(monkeypatch)
    with guard("here", "restart", ["unit-a"]):
        with guard("here", "restart", ["unit-b"]):  # both run from the shared library
            assert _tree_copies.copy_in_progress(tmp_path / "autobot-npu-worker")
        for action, unit in (("start", "unit-a.service"), ("restart", "own-unit")):
            refused = pytest.raises(_Refused, match="the restart of unit-a is still running")
            with refused, guard("here", action, [unit]):
                raise AssertionError(f"{action} of {unit} was allowed")
        assert _tree_copies.copy_in_progress(tmp_path / "autobot-backend")

    async def during_a_deploys_restart():
        components = ["autobot-backend", "autobot_shared"]  # as the real caller names them
        async with _tree_copies.restart_window(components, False, [], ["unit-a"]):
            with guard("here", "restart", ["unit-b"]):
                pass
            with pytest.raises(_Refused), guard("here", "restart", ["unit-a"]):
                raise AssertionError("a unit that a deploy restarts was restarted")

    _run(during_a_deploys_restart())
    assert _tree_copies._IN_USE == []


@pytest.mark.parametrize(("unit", "waits"), [("unit-a", True), ("unit-b", False)])
def test_a_deploys_restart_waits_for_an_asked_for_one_of_the_same_unit(tmp_path, monkeypatch, unit, waits):
    guard, steps = _action_guard(monkeypatch), []

    async def scenario():
        with guard("here", "restart", [unit]):
            restart = asyncio.ensure_future(_restart(["autobot-backend"], False, steps, ["unit-a"]))
            while not (steps or restart.done()):
                await asyncio.sleep(0)
        await restart

    _run(scenario())
    assert steps[:1] == (["waiting for the restart of unit-a, which is still running"] if waits else [])


def test_a_snapshot_is_taken_while_a_service_restarts_but_not_while_we_do(tmp_path, monkeypatch):
    guard = _action_guard(monkeypatch)
    tree, cmd = tmp_path / "autobot-backend", [sys.executable, "-c", ""]
    with guard("here", "restart", ["unit-a"]):
        assert _run(_tree_copies.copy_tree(cmd, tree, "a snapshot", timeout=20, runs_on=False)) == (0, b"")
    with guard("here", "restart", ["own-unit"]), pytest.raises(_tree_copies.CopyInProgress):
        _run(_tree_copies.copy_tree(cmd, tree, "a snapshot", timeout=20, runs_on=False))


def test_a_job_without_a_snapshot_says_so_and_why(monkeypatch):
    monkeypatch.setattr(_tree_copies, "_NO_SNAPSHOT", {})
    monkeypatch.setattr(code_sync, "_compute_deps_changed", AsyncMock(return_value=False))
    _tree_copies.no_snapshot("other", "rsync timed out")
    _changed, steps, _ok = _run(code_sync._run_post_sync_steps("other", "/src", "/dest"))
    assert "no snapshot, so a rollback cannot restore the earlier files: rsync timed out" in steps
    _tree_copies.no_snapshot("other", "an earlier job")
    assert _tree_copies.snapshot_gap("other", "/a/snapshot") == [] == _tree_copies.snapshot_gap("other", None)


def test_a_second_full_update_is_refused_and_clears_only_a_plan_of_its_own(monkeypatch):
    forget, said = AsyncMock(), []
    monkeypatch.setattr(code_sync, "_clear_resume_plan", forget)
    monkeypatch.setattr(code_sync, "_colocated_node_ids", AsyncMock(return_value=["n"]))
    monkeypatch.setattr(code_sync, "run_update_all_nodes", AsyncMock(side_effect=AssertionError("it ran")))

    async def scenario():
        async with _tree_copies.full_update_window():
            await code_sync._ansible_self_update("n")
            forget.assert_not_awaited()
            await code_sync._ansible_self_update("n", said.append)  # from update-all, which wrote the plan itself

    _run(scenario())
    assert "the full update of this machine has not ended" in said[0]
    forget.assert_awaited_once()


def test_the_full_update_does_not_start_over_a_copy_that_cannot_be_ended(tmp_path, monkeypatch):
    monkeypatch.setattr(_tree_copies, "end_running_copies", AsyncMock())  # it gave up on the copy

    async def scenario():
        go = await _start_copy(tmp_path, "autobot-backend")
        try:
            with pytest.raises(_tree_copies.CopyInProgress, match="rsync of autobot-backend has not ended"):
                async with _tree_copies.full_update_window():
                    raise AssertionError("the update ran")
        finally:
            go.touch()
            (use,) = _tree_copies._IN_USE
            await use.ended.wait()
        async with _tree_copies.full_update_window():
            return _tree_copies.copy_in_progress(tmp_path / "autobot-frontend")

    assert "the full update of this machine is still using" in _run(scenario())


def test_a_restart_goes_on_when_the_copy_it_waits_for_could_not_be_started(tmp_path):
    steps: list[str] = []
    started, fail = asyncio.Event(), asyncio.Event()

    async def spawn(*_cmd, **_kwargs):
        started.set()
        await fail.wait()
        raise FileNotFoundError("rsync")

    async def scenario():
        with patch.object(asyncio, "create_subprocess_exec", spawn):
            copying = _tree_copies.copy_tree(["x"], tmp_path / "autobot-backend", "rsync", timeout=1)
            copy = asyncio.ensure_future(copying)
            await started.wait()
            restart = asyncio.ensure_future(_restart(["autobot-backend"], False, steps))
            while not steps:
                await asyncio.sleep(0)
            fail.set()
            with pytest.raises(FileNotFoundError):
                await copy
            await restart

    _run(scenario())
    assert steps[-1] == "rsync: ended"


# --- the callers in code_sync ---------------------------------------------------------------------------------------


def test_a_restore_past_its_limit_is_waited_for_by_the_restart_of_its_component(tmp_path, monkeypatch):
    """The real restore and the real component restart: no ``systemctl`` runs while the restore still writes."""
    go, steps, restarts = tmp_path / "go", [], []

    async def spawn(*cmd, **kwargs):
        if "rsync" in str(cmd[0]):
            return await _REAL_SUBPROCESS_EXEC(sys.executable, "-c", _CHILD, str(go), "0", **kwargs)
        restarts.append((cmd, bool(_tree_copies._IN_USE)))
        return AsyncMock(returncode=0, communicate=AsyncMock(return_value=(b"", b"")))

    (tmp_path / "snap").mkdir()
    restore = code_sync._restore_component_snapshot
    monkeypatch.setitem(restore.__globals__, "_SNAPSHOT_RESTORE_TIMEOUT_S", 0.05)
    monkeypatch.setitem(restore.__globals__, "get_release_component_dir", lambda component: str(tmp_path / component))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(code_sync, "_COMPONENT_SERVICES", {"autobot-backend": ["unit-a"]})
    monkeypatch.setattr(code_sync, "record_backend_start", AsyncMock())

    async def scenario():
        restored = await restore("autobot-backend", str(tmp_path / "snap"), steps)
        restart = asyncio.ensure_future(code_sync._restart_component_services("autobot-backend", steps))
        while not any("waiting for" in step for step in steps):
            await asyncio.sleep(0)
        before = list(restarts)
        go.touch()
        await restart
        return restored, before

    assert _run(scenario()) == (False, [])
    assert restarts, "the restart runs once the restore has ended"


def test_the_guard_against_new_jobs_is_armed_while_our_own_restart_waits(monkeypatch):
    seen: list = []

    @contextlib.asynccontextmanager
    async def window(*_args):
        seen.append(code_sync._restart_is_pending())
        raise OSError("the wait failed")
        yield

    monkeypatch.setattr(code_sync, "restart_window", window)
    with pytest.raises(OSError):
        _run(code_sync._restart_component_services("autobot-slm-backend", [], services=["own-unit"]))
    assert seen == [True]
    assert code_sync._restart_is_pending() is False, "a failed restart must not block every later job"


def test_the_full_update_of_this_machine_starts_after_the_running_copies(monkeypatch):
    order: list = []

    @contextlib.asynccontextmanager
    async def window():
        order.append("wait")
        yield
        order.append("over")

    async def update(*_args, **_kwargs):
        order.append("update")
        return {"success": True, "output": ""}

    monkeypatch.setattr(code_sync, "full_update_window", window)
    monkeypatch.setattr(code_sync, "run_update_all_nodes", update)
    monkeypatch.setattr(code_sync, "_colocated_node_ids", AsyncMock(return_value=["n"]))
    monkeypatch.setattr(code_sync, "restart_cut_the_wait", lambda *_args: True)
    _run(code_sync._ansible_self_update("n"))
    assert order == ["wait", "update", "over"]


def test_the_self_sync_restarts_inside_the_window_and_writes_what_it_waited_for_first(monkeypatch):
    order: list = []

    @contextlib.asynccontextmanager
    async def window(components, restarts_us, steps):
        steps.append("waiting for a copy")
        order.append((tuple(components), restarts_us))
        yield
        order.append("over")

    async def write(_job_id, _node_id, *, message):
        order.append(message)

    async def restart(unit):
        order.append(unit)

    monkeypatch.setattr(code_sync, "restart_window", window)
    monkeypatch.setattr(code_sync, "_update_node_state_db", write)
    monkeypatch.setattr(code_sync, "_restart_slm_service", restart)
    monkeypatch.setattr(code_sync, "_fetch_code_source_connection_info", AsyncMock(return_value=("::1", "", "")))
    monkeypatch.setattr(code_sync, "_rsync_slm_sources", AsyncMock(return_value=True))
    monkeypatch.setattr(code_sync, "_install_slm_pip_dependencies", AsyncMock(return_value=False))
    monkeypatch.setattr(code_sync, "_build_slm_frontend", AsyncMock(return_value=True))
    monkeypatch.setattr(code_sync, "_mark_slm_node_up_to_date", AsyncMock())
    monkeypatch.setitem(sys.modules, "services.code_status", AsyncMock())  # reads the commit of what is copied
    with patch("autobot_shared.network_utils.is_local_ip", return_value=True):
        _run(code_sync._sync_slm_from_code_source("n", "job"))
    assert order == [((), True), "waiting for a copy", "autobot-slm-backend", "nginx", "over"]
