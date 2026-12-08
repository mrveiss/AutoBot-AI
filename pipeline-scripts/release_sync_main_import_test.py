# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The sync workflow runs ``python3 pipeline-scripts/release_sync_main.py`` bare; it must import ``tools`` (#22730)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "release_sync_main.py"


def test_the_script_imports_tools_when_run_bare_from_another_directory(tmp_path: Path) -> None:
    env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    done = subprocess.run(
        [sys.executable, str(SCRIPT), "--help"], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60
    )
    assert "No module named" not in done.stderr
    assert done.returncode == 0
