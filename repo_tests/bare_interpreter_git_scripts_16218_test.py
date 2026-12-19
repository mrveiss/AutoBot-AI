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

import re
import subprocess
import sys
from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests._reach import declare

from autobot_shared.testfile_names import is_test_filename

_GIT_PROBE_IMPORT = re.compile(
    r"^\s*(?:from autobot_shared\.git_probe import|from autobot_shared import git_probe\b"
    r"|import autobot_shared\.git_probe\b)",
    re.M,
)


def _scripts_importing_git_probe(root: Path) -> list[Path]:
    """Every pipeline script that imports the git runner: a new one is covered without editing this file."""
    scripts = sorted((root / "pipeline-scripts").glob("*.py"))
    found = [p for p in scripts if not is_test_filename(p.name)]
    return [p for p in found if _GIT_PROBE_IMPORT.search(p.read_text(encoding="utf-8"))]


#: An empty or shrunken discovery fails instead of passing as clean (branch_sync and train_content_gate today).
GIT_SCRIPT_REACH = declare(
    "bare-interpreter-git-scripts",
    discover=_scripts_importing_git_probe,
    what="pipeline scripts that import the git runner",
    roots=("pipeline-scripts",),
    floor=2,
)

#: The git runner itself, then every bare-interpreter script that imports it.
BARE_IMPORTS = ("autobot_shared.git_probe", *(p.stem for p in _scripts_importing_git_probe(repo_root())))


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


def test_the_discovery_finds_the_known_git_scripts():
    """Contrast for the derived list: it clears its floor, and the two workflow scripts known to import it are found."""
    examined = {p.stem for p in GIT_SCRIPT_REACH.examined(repo_root())}
    assert {"branch_sync", "train_content_gate"} <= examined


def test_the_bare_child_really_has_no_site_packages():
    """Contrast: the settings module needs pydantic, so the same child fails on it -- the check can see a miss."""
    done = _bare_import("autobot_shared.ssot_config")

    assert done.returncode != 0 and "No module named 'pydantic" in done.stderr
