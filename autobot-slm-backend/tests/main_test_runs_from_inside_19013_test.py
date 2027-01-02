# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``main_ensure_local_node_test.py`` passes when started inside ``autobot-slm-backend`` too (#19013).

CI starts pytest at the repository root. The SLM directory has no ini file of its own, so a start inside it
finds the root ``pytest.ini``; this runs that start, which CI does not otherwise do.
It lives in the SLM test tree so CI runs it, and the child it starts, with the SLM's own environment (#16394).
"""

from __future__ import annotations

import re
import subprocess
import sys

from repo_tests._paths import repo_root


def test_the_file_collects_and_passes_from_inside_the_slm_directory() -> None:
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "main_ensure_local_node_test.py"],
        cwd=repo_root() / "autobot-slm-backend",
        capture_output=True,
        text=True,
        timeout=240,
        check=False,
    )
    assert done.returncode == 0, f"{done.stdout}\n{done.stderr}"
    assert " passed" in done.stdout and not re.search(r"\d+ skipped", done.stdout), done.stdout
