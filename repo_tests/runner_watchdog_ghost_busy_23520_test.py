# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A busy runner with no Runner.Worker process is restarted; an unknown worker count never is (#23538 review).

``pgrep -c`` prints ``0`` and exits 1 when nothing matches. The script used to append a second ``0`` through
``|| echo``, so the integer test failed and the ghost-busy runner was reported as genuinely busy. ``curl``,
``pgrep`` and ``sudo`` are stubs; the restart is whatever the ``sudo`` stub records.
"""

import json
import os
import stat
import subprocess
from pathlib import Path

from repo_tests._paths import repo_root

_SCRIPT = repo_root() / "scripts" / "runner-watchdog.sh"
_NAME = "runner-one"


def _stub(path: Path, body: str) -> None:
    path.write_text(f"#!/usr/bin/env bash\n{body}\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def _run(tmp_path: Path, pgrep_body: str) -> tuple[subprocess.CompletedProcess[str], str]:
    stubs = tmp_path / "bin"
    stubs.mkdir()
    api = tmp_path / "api.json"
    api.write_text(json.dumps({"runners": [{"name": _NAME, "status": "online", "busy": True}]}), encoding="utf-8")
    _stub(stubs / "curl", f'cat "{api}"')
    _stub(stubs / "pgrep", pgrep_body)
    restarts = tmp_path / "restarts"
    _stub(stubs / "sudo", f'echo "$@" >> "{restarts}"')
    inventory = tmp_path / "inventory.yaml"
    inventory.write_text(f"runners:\n  - name: {_NAME}\n", encoding="utf-8")
    env = {
        "PATH": f"{stubs}:{os.environ['PATH']}",
        "RUNNER_NAME": _NAME,
        "SERVICE_NAME": "unit.service",
        "GH_TOKEN": "x",  # noqa: S105 - placeholder for the stubbed curl
        "RUNNER_INVENTORY": str(inventory),
    }
    result = subprocess.run(  # noqa: S603 - fixed script path, stubbed environment
        ["bash", str(_SCRIPT)], env=env, capture_output=True, text=True, timeout=60, check=False
    )
    return result, restarts.read_text(encoding="utf-8") if restarts.exists() else ""


def test_a_busy_runner_with_no_worker_process_is_restarted(tmp_path: Path) -> None:
    result, restarts = _run(tmp_path, "echo 0\nexit 1")  # what real pgrep -c does when nothing matches
    assert "GHOST BUSY" in result.stdout, result.stdout + result.stderr
    assert "restart unit.service" in restarts


def test_a_busy_runner_with_a_worker_process_is_left_alone(tmp_path: Path) -> None:
    result, restarts = _run(tmp_path, "echo 2\nexit 0")  # contrast
    assert "genuinely busy (2 worker" in result.stdout, result.stdout + result.stderr
    assert restarts == ""


def test_a_pgrep_that_cannot_run_neither_restarts_nor_reports_a_busy_runner(tmp_path: Path) -> None:
    result, restarts = _run(tmp_path, "exit 3")
    assert result.returncode != 0
    assert "worker count is unknown" in result.stderr
    assert restarts == "" and "genuinely busy" not in result.stdout
