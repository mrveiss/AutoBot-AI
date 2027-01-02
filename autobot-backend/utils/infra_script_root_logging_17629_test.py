# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Importing the phase validator leaves the root logger alone (#17629).

The backend imports it; its import-time ``basicConfig`` wrote every backend log record a second time.
A fresh interpreter, because pytest's own root handlers would turn ``basicConfig`` into a no-op.
"""

from __future__ import annotations

import subprocess  # nosec B404  # runs this interpreter on a constant script
import sys

from autobot_shared.paths import infrastructure_dir, project_root
from testkit.isolated_child import isolated_child_env

_PROBE = """
import logging, sys
sys.path[:0] = [sys.argv[1] + "/shared/scripts", sys.argv[1] + "/shared"]
import scripts.phase_validation_system
assert logging.getLogger().handlers == [], logging.getLogger().handlers
"""


def test_importing_the_phase_validator_adds_no_root_handler(tmp_path):
    result = subprocess.run(  # nosec B603  # fixed argv, no shell
        [sys.executable, "-c", _PROBE, str(infrastructure_dir())],
        cwd=tmp_path,
        env=isolated_child_env(tmp_path, [project_root() / "autobot-backend", project_root()]),
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert result.returncode == 0, result.stderr
