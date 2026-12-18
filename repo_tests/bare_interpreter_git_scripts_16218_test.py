# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The git runner and the CI scripts that use it import on a bare interpreter (#16218).

``sync-branches-with-main.yml`` and the merge-train content gate run their scripts with ``python3`` and no
installed packages. ``autobot_shared.git_probe`` is on their import path, so one module-level import there that
reaches the settings (pydantic) turns every branch sync into a ModuleNotFoundError before any git runs. Each
module is imported in a child with ``-I -S``: no site-packages, no user site, no cwd on the path.
"""

from __future__ import annotations

import subprocess
import sys

import pytest
from repo_tests._paths import repo_root

#: The modules a bare-interpreter workflow imports to run git.
BARE_IMPORTS = ("autobot_shared.git_probe", "branch_sync", "train_content_gate")


def _bare_import(module: str) -> subprocess.CompletedProcess:
    root = repo_root()
    code = f"import sys; sys.path[:0] = [{str(root / 'pipeline-scripts')!r}, {str(root)!r}]; import {module}"
    return subprocess.run(  # nosec B603  # fixed argv: this interpreter, a literal program
        [sys.executable, "-I", "-S", "-c", code], capture_output=True, text=True, timeout=60, cwd=root
    )


@pytest.mark.parametrize("module", BARE_IMPORTS)
def test_the_module_imports_with_no_site_packages(module):
    done = _bare_import(module)

    assert done.returncode == 0, f"{module} does not import on a bare interpreter:\n{done.stderr[-2000:]}"


def test_the_bare_child_really_has_no_site_packages():
    """Contrast: the settings module needs pydantic, so the same child fails on it -- the check can see a miss."""
    done = _bare_import("autobot_shared.ssot_config")

    assert done.returncode != 0 and "No module named 'pydantic" in done.stderr
