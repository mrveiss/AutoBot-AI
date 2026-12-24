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


def test_a_failed_fork_leaves_no_sibling_running(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    started: list[subprocess.Popen[bytes]] = []

    def start(scope: list[str], out: Path) -> int:
        code = "raise SystemExit(1)" if not started else "import time; time.sleep(60)"
        started.append(subprocess.Popen([sys.executable, "-c", code]))  # nosec B603  # fixed argv
        return started[-1].pid

    monkeypatch.setattr(stub_table, "_fork_table", start)

    with pytest.raises(RuntimeError, match="stub table fork failed"):
        stub_table._forked_tables([[], [], []], tmp_path)

    assert len(started) == 3
    for proc in started:
        with pytest.raises(ChildProcessError):  # waited for, so no longer a child of this process
            os.waitpid(proc.pid, os.WNOHANG)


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


@pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="reads the process state from /proc")
def test_a_timeout_kills_the_forks_too(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    marker = tmp_path / "fork.pid"
    code = (
        "import os, pathlib, sys, time\n"
        "pid = os.fork()\n"
        "if pid: pathlib.Path(sys.argv[1]).write_text(str(pid))\n"
        "time.sleep(60)\n"
    )
    monkeypatch.setattr(stub_table, "_TIMEOUT_SECONDS", 5)

    with pytest.raises(subprocess.TimeoutExpired):
        stub_table._run_in_own_group([sys.executable, "-c", code, str(marker)], tmp_path, dict(os.environ))

    pid = int(marker.read_text(encoding="utf-8"))
    deadline = time.monotonic() + 10
    while _is_running(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not _is_running(pid)
