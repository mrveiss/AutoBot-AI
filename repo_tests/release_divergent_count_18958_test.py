# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""sync-main-to-release counts divergence without the release process's own changelog commit (#18958).

release.yml squash-merges its changelog PR into release, so each release leaves one non-merge commit there that main
lacks; the divergence guard then failed every weekly sync from v0.10.0 on. The count script excludes exactly that
commit (changelog subject AND only changelog paths); real work committed to release still counts.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from repo_tests._paths import repo_root

_SCRIPT = repo_root() / "scripts/ci/release_divergent_count.sh"
_GIT = shutil.which("git")
_BASH = shutil.which("bash")
_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_SYSTEM": os.devnull,
}


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run([_GIT, "-C", str(repo), *args], capture_output=True, text=True, env=_ENV, check=True)
    return done.stdout


def _commit(repo: Path, subject: str, *paths: str) -> None:
    for rel in paths:
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(subject + "\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", subject)


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _commit(repo, "initial", "README.md")
    _git(repo, "branch", "release")
    _git(repo, "checkout", "-q", "release")
    return repo


def _count(repo: Path) -> int:
    done = subprocess.run(
        [_BASH, str(_SCRIPT), "main", "release"], cwd=repo, capture_output=True, text=True, env=_ENV, check=True
    )
    return int(done.stdout.strip())


def test_nothing_only_on_release_is_zero(tmp_path: Path) -> None:
    assert _count(_repo(tmp_path)) == 0


def test_the_release_changelog_commit_is_not_divergence(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _commit(repo, "chore(release): changelog for v0.10.0 (#17723)", "CHANGELOG.md", "changelog/v0.10.0.md")
    _commit(repo, "chore(release): changelog and fragments for v0.10.1", "CHANGELOG.md")
    assert _count(repo) == 0


def test_work_committed_straight_to_release_still_counts(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _commit(repo, "fix: a hotfix made on release", "app.py")
    assert _count(repo) == 1


def test_the_changelog_subject_touching_other_files_still_counts(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _commit(repo, "chore(release): changelog for v0.10.0", "CHANGELOG.md", "app.py")
    assert _count(repo) == 1


def test_a_changelog_only_commit_with_another_subject_still_counts(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _commit(repo, "docs: hand edit the changelog", "CHANGELOG.md")
    assert _count(repo) == 1


def test_the_changelog_commit_does_not_hide_a_real_one_beside_it(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _commit(repo, "chore(release): changelog for v0.10.0 (#1)", "CHANGELOG.md")
    _commit(repo, "fix: straight to release", "app.py")
    assert _count(repo) == 1


def test_commits_main_also_has_are_not_counted(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-q", "main")
    _commit(repo, "feat: only on main", "main.py")
    assert _count(repo) == 0
