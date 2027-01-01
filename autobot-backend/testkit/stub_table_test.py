# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The forks ``testkit.stub_table`` starts never outlive a failure (#23531)."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from testkit import stub_table

pytestmark = pytest.mark.skipif(not hasattr(os, "fork"), reason="the stub tables are built with os.fork")


class _Exited(Exception):
    """Stands in for ``os._exit``, which would take the test run with it."""


def test_a_failed_fork_is_loud(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def start(scope: list[str], out: Path) -> int:
        return subprocess.Popen([sys.executable, "-c", "raise SystemExit(1)"]).pid  # nosec B603  # fixed argv

    monkeypatch.setattr(stub_table, "_fork_table", start)

    with pytest.raises(RuntimeError, match="stub table fork failed"):
        stub_table._forked_tables([[]], tmp_path)


def test_the_child_exits_even_when_stderr_cannot_flush(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    statuses: list[int] = []

    def exit_(status: int) -> None:
        statuses.append(status)
        raise _Exited

    def broken_flush() -> None:
        raise OSError("broken pipe")

    monkeypatch.setattr(stub_table.signal, "signal", lambda *args: None)
    monkeypatch.setattr(stub_table.signal, "alarm", lambda seconds: 0)
    monkeypatch.setattr(stub_table, "_describe", lambda scope_conftests: {})
    monkeypatch.setattr(stub_table.os, "_exit", exit_)
    # A namespace, not a class: #18883 reads any test class defining `flush` as a hand-rolled session.
    monkeypatch.setattr(stub_table.sys, "stderr", SimpleNamespace(flush=broken_flush))

    with pytest.raises(_Exited):
        stub_table._describe_and_exit([], tmp_path / "table.json")

    assert statuses == [0]


def _is_running(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rpartition(")")[2].split()[0] != "Z"
    except FileNotFoundError:
        return False


_needs_proc = pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="reads the process state from /proc")

# A group leader with one fork, as the table child has; "fail" makes the leader exit and leave the fork behind.
_LEADER = (
    "import os, pathlib, sys, time\n"
    "pid = os.fork()\n"
    "if pid: pathlib.Path(sys.argv[1]).write_text(str(pid))\n"
    "if pid and sys.argv[2] == 'fail': sys.exit('leader failed')\n"
    "time.sleep(60)\n"
)


def _assert_gone(marker: Path) -> None:
    pid = int(marker.read_text(encoding="utf-8"))
    deadline = time.monotonic() + 10
    while _is_running(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not _is_running(pid)


def _run_leader(tmp_path: Path, mode: str) -> tuple[int, str]:
    argv = [sys.executable, "-c", _LEADER, str(tmp_path / "fork.pid"), mode]
    return stub_table._run_in_own_group(argv, tmp_path, dict(os.environ))


@_needs_proc
def test_a_failed_leader_leaves_no_fork_running(tmp_path: Path) -> None:
    code, stderr = _run_leader(tmp_path, "fail")

    assert code == 1
    assert "leader failed" in stderr
    _assert_gone(tmp_path / "fork.pid")


@_needs_proc
def test_a_timeout_kills_the_forks_too(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(stub_table, "_TIMEOUT_SECONDS", 5)

    with pytest.raises(subprocess.TimeoutExpired):
        _run_leader(tmp_path, "hang")

    _assert_gone(tmp_path / "fork.pid")


def test_the_parents_import_path_cannot_break_the_child(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A collected ``orchestration`` directory on the pytest worker's path shadowed the stdlib ``types``."""
    poison = tmp_path / "poison"
    poison.mkdir()
    (poison / "types.py").write_text("raise ImportError('shadowed stdlib types')\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(poison))
    monkeypatch.setenv("PYTHONPATH", str(poison))
    monkeypatch.chdir(poison)
    backend = Path(__file__).resolve().parents[1]

    interpreter, env = stub_table._child_launch(backend, tmp_path)

    # ``-m`` goes through runpy, which imports ``types``: the failing shape. cwd is the poisoned directory.
    for args in (["-m", "testkit.isolated_child"], ["-c", "import sys; print(sys.path)"]):
        done = subprocess.run(  # nosec B603  # fixed argv
            [*interpreter, *args], cwd=poison, env=env, capture_output=True, text=True, encoding="utf-8", timeout=60
        )
        assert done.returncode == 0, done.stderr
    assert str(poison) not in done.stdout


@pytest.mark.parametrize("failure", [subprocess.TimeoutExpired("child", 1), KeyboardInterrupt()])
def test_a_surviving_group_does_not_replace_what_is_already_raised(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, failure: BaseException
) -> None:
    def wait(self, timeout=None):
        raise failure

    def survives(proc):
        proc.kill()
        raise stub_table.ProcessGroupSurvivedError(proc.pid)

    monkeypatch.setattr(stub_table.subprocess.Popen, "wait", wait)
    monkeypatch.setattr(stub_table, "stop_process_group", survives)

    with pytest.raises(type(failure)):
        stub_table._run_in_own_group([sys.executable, "-c", "pass"], tmp_path, dict(os.environ))
