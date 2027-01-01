# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The #1684 machine-wide pre-commit lock is gone, and what it covered is safe (#24335).

The lock is removed from installed hooks by ``inject-flock-wrapper`` (the path
installed post-checkout hooks already call). The one write two commits in two
worktrees did share, the ``install-post-*`` copies into the common hooks
directory, is a rename now.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml
from repo_tests._paths import repo_root

from autobot_shared.isolated_git import isolated_git_env, make_repo

_ROOT = repo_root()
_STRIPPER = _ROOT / "autobot-infrastructure" / "shared" / "scripts" / "hooks" / "inject-flock-wrapper"

_BEFORE = "#!/usr/bin/env bash\nset -uo pipefail\n"
_AFTER = "\nexec true\n"
_LOCK = (
    "# --- AUTOBOT_FLOCK: serialize pre-commit across worktrees (Issue #1684) ---\n"
    'exec 200>"lock"\n'
    "flock -x -w 120 200\n"
    "# --- END AUTOBOT_FLOCK ---\n"
)


def _run(repo: Path, *command: str) -> subprocess.CompletedProcess:
    return subprocess.run(command, cwd=repo, env=isolated_git_env(), capture_output=True, text=True, check=True)


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    make_repo(repo, default_branch="main")
    (repo / ".git" / "hooks").mkdir(exist_ok=True)
    return repo


@pytest.mark.parametrize("name", ["pre-commit", "pre-commit.pre-commit-framework"])
def test_the_lock_block_is_removed_from_an_installed_hook(tmp_path: Path, name: str) -> None:
    repo = _repo(tmp_path)
    hook = repo / ".git" / "hooks" / name
    hook.write_text(_BEFORE + _LOCK + _AFTER, encoding="utf-8")
    hook.chmod(0o755)

    _run(repo, "bash", str(_STRIPPER))
    _run(repo, "bash", str(_STRIPPER))

    assert hook.read_text(encoding="utf-8") == _BEFORE + _AFTER
    assert os.access(hook, os.X_OK)


def test_a_hook_without_the_lock_is_not_given_one(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.write_text(_BEFORE + _AFTER, encoding="utf-8")

    _run(repo, "bash", str(_STRIPPER))

    assert hook.read_text(encoding="utf-8") == _BEFORE + _AFTER


def test_a_block_without_its_end_marker_is_left_alone(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    hook = repo / ".git" / "hooks" / "pre-commit"
    broken = _BEFORE + _LOCK.replace("# --- END AUTOBOT_FLOCK ---\n", "") + _AFTER
    hook.write_text(broken, encoding="utf-8")

    _run(repo, "bash", str(_STRIPPER))

    assert hook.read_text(encoding="utf-8") == broken


@pytest.mark.parametrize("name", ["post-checkout", "post-commit", "post-merge"])
def test_a_shared_hook_is_installed_by_rename(tmp_path: Path, name: str) -> None:
    """An in-place ``cp`` keeps the inode, so a shell running the hook reads on in new content."""
    config = yaml.safe_load((_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8"))
    entry = next(h["entry"] for r in config["repos"] for h in r["hooks"] if h["id"] == f"install-{name}")
    repo = _repo(tmp_path)
    (repo / "scripts" / "hooks").mkdir(parents=True)
    (repo / "scripts" / "hooks" / name).write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    installed = repo / ".git" / "hooks" / name
    installed.write_text("#!/bin/sh\n# older\n", encoding="utf-8")
    before = installed.stat().st_ino

    _run(repo, "bash", "-c", entry.removeprefix("bash -c '").removesuffix("'"))

    assert installed.read_text(encoding="utf-8") == "#!/bin/sh\nexit 0\n"
    assert installed.stat().st_ino != before
    assert os.access(installed, os.X_OK)
