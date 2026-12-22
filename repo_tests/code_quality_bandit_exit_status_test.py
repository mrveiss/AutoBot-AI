# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The code-quality bandit step sends findings to the gate and fails loudly when bandit cannot run (#23520).

bandit exits 0 clean, 1 on findings and 2 or more on an error. The step used to end the scanner line in ``|| true``,
so an error (no report written) was indistinguishable from "no findings" until the gate tripped over a missing file.
The step now keeps the status: 0 and 1 go to ``security_scan_gate.py``, which judges them; anything higher fails the
step at once and the gate never runs. Proved by running the step's own script with a stub ``python3``.
"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest
import yaml
from repo_tests._paths import repo_root

_WORKFLOW = repo_root() / ".github" / "workflows" / "_gate-code-quality.yml"
_STEP = "Security check with bandit"

_STUB = """#!/bin/bash
case "$*" in
  *"-m bandit"*) exit "${FAKE_BANDIT_STATUS}" ;;
  *security_scan_gate.py*) touch gate-called; exit 0 ;;
esac
exit 99
"""


def _step_script() -> str:
    document = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))
    steps = [s for job in document["jobs"].values() for s in job.get("steps", []) if s.get("name") == _STEP]
    assert len(steps) == 1, f"expected exactly one {_STEP!r} step, found {len(steps)}"
    return steps[0]["run"]


def _run(tmp_path: Path, status: int) -> tuple[int, bool]:
    stub = tmp_path / "bin" / "python3"
    stub.parent.mkdir()
    stub.write_text(_STUB, encoding="utf-8")
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    env = {**os.environ, "PATH": f"{stub.parent}:{os.environ['PATH']}", "FAKE_BANDIT_STATUS": str(status)}
    result = subprocess.run(
        ["bash", "-e", "-c", _step_script()], cwd=tmp_path, env=env, capture_output=True, text=True, check=False
    )
    return result.returncode, (tmp_path / "gate-called").exists()


@pytest.mark.parametrize("status", [0, 1])
def test_clean_and_findings_exits_go_to_the_gate(tmp_path: Path, status: int) -> None:
    returncode, gate_called = _run(tmp_path, status)
    assert gate_called, f"bandit exit {status} must reach security_scan_gate.py, which judges the report"
    assert returncode == 0


@pytest.mark.parametrize("status", [2, 3])
def test_a_bandit_error_fails_the_step_before_the_gate(tmp_path: Path, status: int) -> None:
    returncode, gate_called = _run(tmp_path, status)
    assert returncode == status, "a bandit error must fail the step with bandit's own status"
    assert not gate_called, "the gate must not run over a report bandit never wrote"


def test_the_scanner_line_is_not_swallowed_by_or_true() -> None:
    assert "|| true" not in _step_script()
