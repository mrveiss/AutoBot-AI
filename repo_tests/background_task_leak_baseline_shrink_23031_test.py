# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The background-task leak baseline may only shrink against its base revision (#23031).

The guard fails a leaking test that is not baselined, so a nodeid ADDED to the baseline silences a new leak.
The leak guard's docstring says the file only shrinks; this is what holds it to that, against the same base
every other ratchet reads (``repo_tests/_ratchet_base.py``).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests.background_task_leak_guard import _BASELINE_NAME, _load_baseline, baseline_additions

from autobot_shared.isolated_git import git, make_repo

_REL = Path("repo_tests") / _BASELINE_NAME


def _commit_baseline(repo: Path, body: str | None) -> str:
    """Commit *body* as the baseline (None: a commit without the file) and return the sha."""
    path = repo / _REL
    path.parent.mkdir(exist_ok=True)
    if body is None:
        (repo / "other.txt").write_text("x\n", encoding="utf-8")
    else:
        path.write_text(body, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "c")
    return git(repo, "rev-parse", "HEAD").stdout.strip()


def _based_on(repo: Path, sha: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    monkeypatch.setenv("AUTOBOT_RATCHET_BASE_SHA", sha)


def test_the_baseline_has_no_entry_the_base_revision_lacks():
    root = repo_root()
    added = baseline_additions(root, _load_baseline(root / _REL))
    assert not added, f"{_BASELINE_NAME} only shrinks; fix the leak instead of baselining it. Added: {added}"


def test_an_added_nodeid_is_reported(tmp_path, monkeypatch):
    repo = make_repo(tmp_path / "r")
    base = _commit_baseline(repo, "# c\na.py::t1\nb.py::t2\n")
    _based_on(repo, base, monkeypatch)

    assert baseline_additions(repo, frozenset({"a.py::t1", "c.py::t3"})) == ["c.py::t3"]


def test_a_removal_is_allowed(tmp_path, monkeypatch):
    repo = make_repo(tmp_path / "r")
    base = _commit_baseline(repo, "a.py::t1\nb.py::t2\n")
    _based_on(repo, base, monkeypatch)

    assert baseline_additions(repo, frozenset({"a.py::t1"})) == []


def test_a_base_without_the_file_is_the_initial_freeze(tmp_path, monkeypatch):
    repo = make_repo(tmp_path / "r")
    base = _commit_baseline(repo, None)
    _based_on(repo, base, monkeypatch)

    assert baseline_additions(repo, frozenset({"a.py::t1"})) == []
