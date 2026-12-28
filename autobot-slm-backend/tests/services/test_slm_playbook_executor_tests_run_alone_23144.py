# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss

"""#23144, #23192: each SLM test that loads ``playbook_executor.py`` under a stubbed ``services`` passes alone.

Their stub lists must name every ``services.*`` submodule the real file imports; a missing one is
masked whenever an earlier-collected file already put the real module in ``sys.modules``, and only
fails when the file is collected in its own process. A fresh interpreter per file is the proof, and the file
is run there, not only collected: a stub that lets it import but not behave fails only when it runs alone (#23192).
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from repo_tests._paths import repo_root

_SERVICES_TESTS = Path(__file__).resolve().parent
_REPO_ROOT = repo_root()
_RUN_TIMEOUT_S = 300


def _run_alone(file_name: str) -> subprocess.CompletedProcess:
    """One file run in a fresh interpreter; the caller's ``PYTEST_ADDOPTS`` must not leak in."""
    env = {k: v for k, v in os.environ.items() if k != "PYTEST_ADDOPTS"}
    return subprocess.run(  # noqa: S603 — fixed argv, no shell, local interpreter only
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            str(_SERVICES_TESTS / file_name),
        ],
        cwd=_REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=_RUN_TIMEOUT_S,
    )


@pytest.mark.parametrize(
    "file_name",
    [
        pytest.param("test_dynamic_inventory_group_vars_11781.py", id="11781"),
        pytest.param("test_self_update_systemd_detach_11492.py", id="11492"),
        pytest.param("test_wizard_inventory_parity_14286.py", id="14286"),
        pytest.param("test_role_group_ownership_parity_19197.py", id="19197"),
    ],
)
def test_file_passes_in_a_fresh_process(file_name: str) -> None:
    """Run one file alone, from the repo root, so no sibling's import order can mask a gap (#23192)."""
    result = _run_alone(file_name)
    tail = f"{result.stdout[-4000:]}{result.stderr[-2000:]}"
    assert result.returncode == 0, f"{file_name} did not pass alone:\n{tail}"
    passed = re.search(r"(\d+) passed", result.stdout)
    assert passed and int(passed.group(1)) >= 1, f"{file_name} ran no passing test:\n{tail}"
