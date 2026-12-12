# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The shared hooks directory is installed from the main checkout on main only (#17921).

``.git/hooks`` serves every worktree, but ``post-checkout`` and ``post-merge``
used to install from whichever tree triggered them, so a stale worktree
downgraded the hooks of every session and a branch carrying an unreviewed hook
upgraded them to code no review had passed.

Every test drives the REAL hooks in a throwaway repository, through real
``git worktree add`` / ``checkout`` / ``merge``. The positive tests (the main
checkout on main DOES install) are what keep the negative ones from passing
against a hook that had stopped syncing at all.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from repo_tests._paths import repo_root

from autobot_shared.isolated_git import git, make_repo

_ROOT = repo_root()
_POST_CHECKOUT = _ROOT / "scripts" / "hooks" / "post-checkout"
_POST_MERGE = _ROOT / "scripts" / "hooks" / "post-merge"
_INSTALLER = _ROOT / "scripts" / "install-git-hooks.sh"
_GUARD_LIB_REL = "scripts/lib/hook-sync-guard.sh"
_GUARD_LIB = _ROOT / _GUARD_LIB_REL
_SKIP_LINE = "shared hooks not synced"
_MAIN_PRE_PUSH = "#!/bin/bash\n# AutoBot pre-push: main\n"
_BRANCH_PRE_PUSH = "#!/bin/bash\n# AutoBot pre-push: unmerged branch\n"
_NEWER = "\n# a newer tracked copy, appended after the exit\n"


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return git(cwd, *args, check=False)


def _write(path: Path, text: str, mode: int = 0o755) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    os.chmod(path, mode)


def _seed(tmp_path: Path) -> Path:
    """A repo on main tracking the real hooks and installer, with the real hooks installed."""
    repo = make_repo(tmp_path / "repo", default_branch="main")
    for src, rel in ((_POST_CHECKOUT, "scripts/hooks/post-checkout"), (_POST_MERGE, "scripts/hooks/post-merge")):
        _write(repo / rel, src.read_text(encoding="utf-8"))
        _write(repo / ".git" / "hooks" / src.name, src.read_text(encoding="utf-8"))
    _write(repo / _GUARD_LIB_REL, _GUARD_LIB.read_text(encoding="utf-8"), 0o644)
    _write(repo / "scripts" / "install-git-hooks.sh", _INSTALLER.read_text(encoding="utf-8"))
    _write(repo / "tools" / "git-hooks" / "pre-push", _MAIN_PRE_PUSH)
    _write(repo / ".git" / "hooks" / "pre-push", _MAIN_PRE_PUSH)
    _git(repo, "add", "-A")
    _git(repo, "commit", "--quiet", "-m", "seed")
    _git(repo, "branch", "other")
    return repo


def _newer_post_checkout(repo: Path) -> str:
    """Track a newer post-checkout in ``repo``; the installed copy stays the seed one."""
    newer = _POST_CHECKOUT.read_text(encoding="utf-8") + _NEWER
    _write(repo / "scripts" / "hooks" / "post-checkout", newer)
    _git(repo, "commit", "--quiet", "-am", "newer hook")
    return newer


def _installed(repo: Path, name: str) -> str:
    return (repo / ".git" / "hooks" / name).read_text(encoding="utf-8")


def test_a_linked_worktree_checkout_does_not_replace_the_shared_hook(tmp_path: Path) -> None:
    repo = _seed(tmp_path)
    seeded = _installed(repo, "post-checkout")
    _newer_post_checkout(repo)
    added = _git(repo, "worktree", "add", "-b", "feat", str(tmp_path / "wt"), "main")
    assert added.returncode == 0, f"the hook failed the checkout: {added.stderr}"
    assert _SKIP_LINE in added.stderr and "linked worktree" in added.stderr, added.stderr
    assert _installed(repo, "post-checkout") == seeded, "a linked worktree replaced the shared post-checkout"
    switched = _git(tmp_path / "wt", "checkout", "-q", "other")
    assert switched.returncode == 0 and _installed(repo, "post-checkout") == seeded


def test_the_main_checkout_off_main_does_not_replace_the_shared_hook(tmp_path: Path) -> None:
    repo = _seed(tmp_path)
    seeded = _installed(repo, "post-checkout")
    newer = _newer_post_checkout(repo)
    switched = _git(repo, "checkout", "other")
    assert switched.returncode == 0, switched.stderr
    assert "not 'main'" in switched.stderr and _SKIP_LINE in switched.stderr, switched.stderr
    assert _installed(repo, "post-checkout") == seeded
    assert _git(repo, "checkout", "main").returncode == 0
    assert _installed(repo, "post-checkout") == newer, "the main checkout on main must install (positive control)"


def test_a_worktree_merge_does_not_install_an_unmerged_pre_push(tmp_path: Path) -> None:
    repo = _seed(tmp_path)
    wt = tmp_path / "wt"
    _git(repo, "worktree", "add", "-b", "feat", str(wt), "main")
    _write(wt / "tools" / "git-hooks" / "pre-push", _BRANCH_PRE_PUSH)
    _git(wt, "commit", "--quiet", "-am", "branch hook")
    _write(repo / "extra.txt", "x\n", 0o644)
    _git(repo, "add", "-A")
    _git(repo, "commit", "--quiet", "-m", "main moves")
    merged = _git(wt, "merge", "--no-edit", "main")
    assert merged.returncode == 0, merged.stderr
    assert _SKIP_LINE in merged.stderr, merged.stderr
    assert _installed(repo, "pre-push") == _MAIN_PRE_PUSH, "a feature-branch merge installed its own pre-push"


def test_a_merge_on_main_in_the_main_checkout_installs_the_new_pre_push(tmp_path: Path) -> None:
    repo = _seed(tmp_path)
    _git(repo, "checkout", "-q", "-b", "feat")
    _write(repo / "tools" / "git-hooks" / "pre-push", _BRANCH_PRE_PUSH)
    _git(repo, "commit", "--quiet", "-am", "new hook")
    _git(repo, "checkout", "-q", "main")
    _write(repo / "extra.txt", "x\n", 0o644)
    _git(repo, "add", "-A")
    _git(repo, "commit", "--quiet", "-m", "main moves")
    merged = _git(repo, "merge", "--no-edit", "feat")
    assert merged.returncode == 0, merged.stderr
    assert _SKIP_LINE not in merged.stderr, merged.stderr
    assert _installed(repo, "pre-push") == _BRANCH_PRE_PUSH, "the main checkout on main did not install"


def test_a_worktree_whose_tree_lacks_the_guard_library_skips_and_does_not_install(tmp_path: Path) -> None:
    repo = _seed(tmp_path)
    seeded = _installed(repo, "post-checkout")
    _newer_post_checkout(repo)
    _git(repo, "rm", "-q", _GUARD_LIB_REL)
    _git(repo, "commit", "--quiet", "-m", "tree without the library")
    added = _git(repo, "worktree", "add", "-b", "feat", str(tmp_path / "wt"), "main")
    assert added.returncode == 0, f"the hook failed the checkout: {added.stderr}"
    assert _SKIP_LINE in added.stderr, added.stderr
    assert _installed(repo, "post-checkout") == seeded, "a library-less worktree replaced the shared post-checkout"


def test_a_missing_guard_library_everywhere_fails_closed_without_failing_the_checkout(tmp_path: Path) -> None:
    repo = _seed(tmp_path)
    seeded = _installed(repo, "post-checkout")
    _newer_post_checkout(repo)
    _git(repo, "checkout", "-q", "other")
    (repo / _GUARD_LIB_REL).unlink()
    switched = _git(repo, "checkout", "main")
    assert switched.returncode == 0, switched.stderr
    assert _SKIP_LINE in switched.stderr and "guard library missing" in switched.stderr, switched.stderr
    assert _installed(repo, "post-checkout") == seeded, "a missing guard library must fail closed"
