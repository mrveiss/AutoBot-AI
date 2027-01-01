# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The startup coordinator never marks a surviving process group STOPPED (#19898).

``autobot-infrastructure`` tests are not collected by CI (#14131), so this lives here.
"""

from __future__ import annotations

import asyncio
import fcntl
import json
import logging
import os
import sys
from types import ModuleType, SimpleNamespace

import pytest
from repo_tests._paths import repo_root

from autobot_shared.process_group import ProcessGroupSurvivedError
from autobot_shared.testkit.module_loader import load_module_from_path

_SCRIPTS = repo_root() / "autobot-infrastructure" / "shared" / "scripts"


@pytest.fixture
def coordinator_module(monkeypatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(_SCRIPTS))
    # Registered while it executes (its dataclass looks itself up there), then taken out again.
    return load_module_from_path("startup_coordinator_19898", _SCRIPTS / "startup_coordinator.py", transient=True)


@pytest.fixture
def groups(coordinator_module, monkeypatch) -> dict[int, str | None]:
    """The groups that "run": ``{pid: its leader's start id, None once it is gone}``. Nothing real is read."""
    live: dict[int, str | None] = {}
    state = sys.modules["startup_state"]
    monkeypatch.setattr(state, "boot_id", lambda: "now")
    monkeypatch.setattr(state, "process_group_is_running", lambda pid: pid in live)
    monkeypatch.setattr(state, "process_start_id", live.get)
    monkeypatch.setattr(coordinator_module, "process_start_id", live.get)
    return live


def _coordinator(module: ModuleType, tmp_path):
    coordinator = module.StartupCoordinator()
    coordinator.startup_state_file = tmp_path / "startup_state.json"
    return coordinator


def _stopping(module: ModuleType, tmp_path):
    coordinator = _coordinator(module, tmp_path)
    coordinator.processes["backend"] = SimpleNamespace(pid=4242)
    coordinator.components["backend"].pid = 4242
    coordinator.components["backend"].state = module.ComponentState.READY
    return coordinator


def _leftover(tmp_path, *, name: str = "backend", started: str | None = "now:1000") -> None:
    """A state file of an earlier run; ``started=None`` is a record that holds no start id."""
    record = {"state": "ready", "pid": 4242} | ({} if started is None else {"pid_started": started})
    (tmp_path / "startup_state.json").write_text(json.dumps({name: record}), encoding="utf-8")


def _saved(tmp_path) -> dict:
    return json.loads((tmp_path / "startup_state.json").read_text(encoding="utf-8"))


def _recording_stop(monkeypatch, groups) -> list[int]:
    stopped: list[int] = []

    def _stop(pid):
        stopped.append(pid)
        del groups[pid]

    monkeypatch.setattr(sys.modules["startup_state"], "stop_process_group_id", _stop)
    return stopped


def _fake_start(coordinator, module: ModuleType, monkeypatch) -> dict[str, str]:
    """Stand in for ``start_component``; returns the state each component was started from."""
    started: dict[str, str] = {}

    async def _start(component):
        started[component.name] = component.state.value
        component.state = module.ComponentState.READY
        return True

    monkeypatch.setattr(coordinator, "start_component", _start)
    return started


def _survives(process):
    raise ProcessGroupSurvivedError(getattr(process, "pid", process))


def test_a_survivor_keeps_its_state_and_is_logged(coordinator_module, groups, monkeypatch, tmp_path, caplog) -> None:
    monkeypatch.setattr(coordinator_module, "stop_process_group", _survives)
    groups[4242] = "now:1000"
    coordinator = _stopping(coordinator_module, tmp_path)

    with caplog.at_level(logging.ERROR):
        coordinator.stop_all()

    assert coordinator.components["backend"].state is coordinator_module.ComponentState.READY
    saved = json.loads(coordinator.startup_state_file.read_text(encoding="utf-8"))["backend"]
    assert (saved["state"], saved["pid"]) == ("ready", 4242)
    assert any("still running" in record.getMessage() for record in caplog.records)


def test_a_stopped_group_is_marked_stopped(coordinator_module, groups, monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(coordinator_module, "stop_process_group", lambda process: True)
    coordinator = _stopping(coordinator_module, tmp_path)

    coordinator.stop_all()

    assert coordinator.components["backend"].state is coordinator_module.ComponentState.STOPPED
    assert not coordinator.startup_state_file.exists()


@pytest.mark.asyncio
async def test_a_start_beside_a_survivor_is_refused(coordinator_module, groups, monkeypatch, tmp_path, caplog) -> None:
    _leftover(tmp_path)
    groups[4242] = "now:1000"
    coordinator = _coordinator(coordinator_module, tmp_path)
    started = _fake_start(coordinator, coordinator_module, monkeypatch)

    with caplog.at_level(logging.ERROR):
        assert await asyncio.wait_for(coordinator.startup_sequence(), timeout=5) is False

    assert started == {}
    assert any("4242" in record.getMessage() for record in caplog.records)


@pytest.mark.asyncio
@pytest.mark.parametrize("leader", [None, "now:1001"], ids=["process gone", "pid reused a tick later"])
async def test_a_start_over_a_dead_record_begins_from_pending(
    coordinator_module, groups, monkeypatch, tmp_path, leader
) -> None:
    """The file says READY; nothing of it runs, or the pid now belongs to a later process."""
    _leftover(tmp_path)
    if leader is not None:
        groups[4242] = leader
    coordinator = _coordinator(coordinator_module, tmp_path)
    started = _fake_start(coordinator, coordinator_module, monkeypatch)

    assert await asyncio.wait_for(coordinator.startup_sequence(), timeout=5) is True

    assert started == dict.fromkeys(coordinator.components, "pending")


def test_saving_keeps_a_running_record_of_an_earlier_run(coordinator_module, groups, tmp_path) -> None:
    _leftover(tmp_path)
    groups[4242] = "now:1000"

    _coordinator(coordinator_module, tmp_path).save_state()

    saved = json.loads((tmp_path / "startup_state.json").read_text(encoding="utf-8"))
    assert saved["backend"]["pid"] == 4242


def test_stop_in_a_new_process_stops_the_recorded_group(coordinator_module, groups, monkeypatch, tmp_path) -> None:
    _leftover(tmp_path)
    groups[4242] = "now:1000"
    stopped: list[int] = []

    def _stop(pid):
        stopped.append(pid)
        del groups[pid]

    monkeypatch.setattr(sys.modules["startup_state"], "stop_process_group_id", _stop)
    coordinator = _coordinator(coordinator_module, tmp_path)

    assert coordinator.stop_recorded() is True
    assert stopped == [4242]
    assert not coordinator.startup_state_file.exists()


def test_stop_keeps_the_record_of_a_survivor(coordinator_module, groups, monkeypatch, tmp_path) -> None:
    _leftover(tmp_path)
    groups[4242] = "now:1000"
    monkeypatch.setattr(sys.modules["startup_state"], "stop_process_group_id", _survives)
    coordinator = _coordinator(coordinator_module, tmp_path)

    assert coordinator.stop_recorded() is False
    assert coordinator.startup_state_file.exists()


@pytest.mark.asyncio
async def test_the_stop_option_exits_non_zero_when_something_survives(coordinator_module, monkeypatch) -> None:
    monkeypatch.setattr(coordinator_module.StartupCoordinator, "stop_recorded", lambda self: False)
    monkeypatch.setattr(coordinator_module.signal, "signal", lambda *args: None)
    monkeypatch.setattr(sys, "argv", ["startup_coordinator.py", "--stop"])

    with pytest.raises(SystemExit) as exited:
        await coordinator_module.main()

    assert exited.value.code == 1


def test_a_saved_state_can_be_read_back(coordinator_module, groups, tmp_path) -> None:
    """``--status`` shows the saved state: an enum saved as ``ComponentState.READY`` could not be loaded."""
    saving = _stopping(coordinator_module, tmp_path)
    saving.save_state()
    reading = _coordinator(coordinator_module, tmp_path)

    reading.load_state()

    assert reading.components["backend"].state is coordinator_module.ComponentState.READY


@pytest.mark.asyncio
async def test_a_group_without_its_leader_is_reported_never_signalled(
    coordinator_module, groups, monkeypatch, tmp_path, caplog
) -> None:
    """The number may have been handed out again to a group whose leader has ended too."""
    _leftover(tmp_path)
    groups[4242] = None
    stopped = _recording_stop(monkeypatch, groups)
    coordinator = _coordinator(coordinator_module, tmp_path)
    started = _fake_start(coordinator, coordinator_module, monkeypatch)

    with caplog.at_level(logging.ERROR):
        assert coordinator.stop_recorded() is False
        assert await asyncio.wait_for(coordinator.startup_sequence(), timeout=5) is False

    assert (stopped, started) == ([], {})
    assert _saved(tmp_path)["backend"]["pid"] == 4242
    assert any("backend" in m and "4242" in m for m in (record.getMessage() for record in caplog.records))


def test_a_record_without_a_start_id_is_reported_never_signalled(
    coordinator_module, groups, monkeypatch, tmp_path
) -> None:
    _leftover(tmp_path, started=None)
    groups[4242] = "now:1000"
    stopped = _recording_stop(monkeypatch, groups)
    coordinator = _coordinator(coordinator_module, tmp_path)

    coordinator.save_state()

    assert coordinator.stop_recorded() is False
    assert stopped == []
    assert _saved(tmp_path)["backend"]["pid"] == 4242


def test_a_record_of_an_earlier_boot_is_never_ours(coordinator_module, groups, monkeypatch, tmp_path) -> None:
    _leftover(tmp_path, started="before:1000")
    groups[4242] = None  # whatever holds the number now, its leader gone
    stopped = _recording_stop(monkeypatch, groups)

    assert _coordinator(coordinator_module, tmp_path).stop_recorded() is True
    assert stopped == []


def test_a_record_of_a_name_no_longer_listed_is_kept(coordinator_module, groups, tmp_path) -> None:
    _leftover(tmp_path, name="retired")
    groups[4242] = "now:1000"

    _coordinator(coordinator_module, tmp_path).save_state()

    assert _saved(tmp_path)["retired"]["pid"] == 4242


def test_an_interrupted_save_leaves_the_earlier_record(coordinator_module, groups, monkeypatch, tmp_path) -> None:
    _leftover(tmp_path)
    before = (tmp_path / "startup_state.json").read_text(encoding="utf-8")

    def _interrupted(*_args):
        raise OSError("interrupted")

    monkeypatch.setattr(os, "replace", _interrupted)
    _coordinator(coordinator_module, tmp_path).save_state()

    assert (tmp_path / "startup_state.json").read_text(encoding="utf-8") == before
    assert sorted(os.listdir(tmp_path)) == ["startup_state.json", "startup_state.json.lock"]


@pytest.mark.asyncio
async def test_the_pid_is_saved_before_the_first_health_check(
    coordinator_module, groups, monkeypatch, tmp_path
) -> None:
    groups[4242] = "now:1000"
    coordinator = _coordinator(coordinator_module, tmp_path)
    monkeypatch.setattr(coordinator_module.subprocess, "Popen", lambda *a, **k: SimpleNamespace(pid=4242))
    seen: list[tuple] = []

    async def _health(component, process):
        record = _saved(tmp_path)["backend"]
        seen.append((record["pid"], record["pid_started"]))
        return True

    monkeypatch.setattr(coordinator, "_wait_for_component_health", _health)

    assert await coordinator.start_component(coordinator.components["backend"]) is True
    assert seen == [(4242, "now:1000")]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("leader", "ready"),
    [("now:1000", True), ("now:2000", False), (None, False)],
    ids=["certainly ours", "gone", "cannot tell"],
)
async def test_a_dependency_outside_the_targets_counts_only_when_certainly_ours(
    coordinator_module, groups, monkeypatch, tmp_path, leader, ready
) -> None:
    _leftover(tmp_path)
    groups[4242] = leader
    coordinator = _coordinator(coordinator_module, tmp_path)
    started = _fake_start(coordinator, coordinator_module, monkeypatch)

    assert await asyncio.wait_for(coordinator.startup_sequence({"frontend"}), timeout=5) is ready

    assert started == ({"frontend": "pending"} if ready else {})


def test_each_group_is_judged_right_before_its_own_signal(coordinator_module, groups, monkeypatch, tmp_path) -> None:
    records = {
        "backend": {"state": "ready", "pid": 4242, "pid_started": "now:1000"},
        "frontend": {"state": "ready", "pid": 4343, "pid_started": "now:1000"},
    }
    (tmp_path / "startup_state.json").write_text(json.dumps(records), encoding="utf-8")
    groups.update({4242: "now:1000", 4343: "now:1000"})
    stopped: list[int] = []

    def _stop(pid):
        stopped.append(pid)
        del groups[pid]
        groups[4343] = "now:5000"  # the second number changes hands while the first is being stopped

    monkeypatch.setattr(sys.modules["startup_state"], "stop_process_group_id", _stop)

    assert _coordinator(coordinator_module, tmp_path).stop_recorded() is True
    assert stopped == [4242]


def _locked(tmp_path) -> bool:
    """True while someone holds the state file's lock."""
    with open(tmp_path / "startup_state.json.lock", "a", encoding="utf-8") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


def _spawning(coordinator_module, coordinator, monkeypatch, popen) -> None:
    async def _healthy(component, process):
        return True

    monkeypatch.setattr(coordinator_module.subprocess, "Popen", popen)
    monkeypatch.setattr(coordinator, "_wait_for_component_health", _healthy)


@pytest.mark.asyncio
async def test_a_start_that_cannot_be_recorded_is_stopped(coordinator_module, groups, monkeypatch, tmp_path) -> None:
    coordinator = _coordinator(coordinator_module, tmp_path)
    process = SimpleNamespace(pid=4242)
    _spawning(coordinator_module, coordinator, monkeypatch, lambda *a, **k: process)
    stopped: list = []
    monkeypatch.setattr(coordinator_module, "stop_process_group", stopped.append)

    def _full_disk(*_args):
        raise OSError("no space left")

    monkeypatch.setattr(coordinator_module, "write_state", _full_disk)
    backend = coordinator.components["backend"]

    assert await coordinator.start_component(backend) is False
    assert stopped == [process]
    assert backend.state is coordinator_module.ComponentState.FAILED


@pytest.mark.asyncio
async def test_a_component_another_coordinator_started_is_not_started_again(
    coordinator_module, groups, monkeypatch, tmp_path
) -> None:
    """Both coordinators passed the check at the top of the sequence; the record is looked at again."""
    _leftover(tmp_path)
    groups[4242] = "now:1000"
    coordinator = _coordinator(coordinator_module, tmp_path)
    spawned: list = []
    _spawning(coordinator_module, coordinator, monkeypatch, lambda *a, **k: spawned.append(a))

    assert await coordinator.start_component(coordinator.components["backend"]) is False
    assert spawned == []
    assert _saved(tmp_path)["backend"]["pid"] == 4242


@pytest.mark.asyncio
async def test_start_and_stop_hold_the_state_lock(coordinator_module, groups, monkeypatch, tmp_path) -> None:
    groups[4242] = "now:1000"
    coordinator = _coordinator(coordinator_module, tmp_path)
    held: list[bool] = []

    def _popen(*_args, **_kwargs):
        held.append(_locked(tmp_path))
        return SimpleNamespace(pid=4242)

    def _stop(pid):
        held.append(_locked(tmp_path))
        del groups[pid]

    _spawning(coordinator_module, coordinator, monkeypatch, _popen)
    monkeypatch.setattr(sys.modules["startup_state"], "stop_process_group_id", _stop)

    assert await coordinator.start_component(coordinator.components["backend"]) is True
    assert coordinator.stop_recorded() is True
    assert held == [True, True]
    assert not _locked(tmp_path)
