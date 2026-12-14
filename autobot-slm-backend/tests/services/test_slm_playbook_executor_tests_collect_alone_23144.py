# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss

"""#23144: each SLM test that loads ``playbook_executor.py`` under a stubbed ``services`` collects alone.

Their stub lists must name every ``services.*`` submodule the real file imports; a missing one is
masked whenever an earlier-collected file already put the real module in ``sys.modules``, and only
fails when the file is collected in its own process. A fresh interpreter per file is the proof.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

_SERVICES_TESTS = Path(__file__).resolve().parent
_REPO_ROOT = _SERVICES_TESTS.parents[2]
_COLLECT_TIMEOUT_S = 300


@pytest.mark.parametrize(
    "file_name",
    [
        pytest.param("test_dynamic_inventory_group_vars_11781.py", id="11781"),
        pytest.param("test_self_update_systemd_detach_11492.py", id="11492"),
        pytest.param("test_wizard_inventory_parity_14286.py", id="14286"),
        pytest.param("test_role_group_ownership_parity_19197.py", id="19197"),
    ],
)
def test_file_collects_in_a_fresh_process(file_name: str) -> None:
    """Collect one file alone, from the repo root, so no sibling's import order can mask a gap."""
    result = subprocess.run(  # noqa: S603 — fixed argv, no shell, local interpreter only
        [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            "-p",
            "no:cacheprovider",
            str(_SERVICES_TESTS / file_name),
        ],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=_COLLECT_TIMEOUT_S,
    )
    assert result.returncode == 0, f"{file_name} did not collect alone:\n{result.stdout[-4000:]}{result.stderr[-2000:]}"
