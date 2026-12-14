# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#16218: the former hand-rolled git call sites run through the canonical ``git_probe`` helpers.

Each test runs the real call against a real repository while the ambient environment carries
``GIT_CONFIG_*`` that makes git refuse the repository (an unsupported format version). The
ambient four-variable scrub leaves those in place; the strict scrub ``run_git`` / ``start_git``
apply removes them, so the call still works.
"""

import asyncio
import subprocess
from pathlib import Path

import pytest

from api.analytics_precommit import get_file_content, get_staged_files
from autobot_shared.isolated_git import isolated_git_env
from code_intelligence.code_evolution_miner import _run_git as miner_run_git
from services.task_workspace import release_workspace
from skills.promoter import _run_git_must_succeed
from utils.branch_metrics import BranchMetricsCollector


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True, env=isolated_git_env()
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A one-commit repo, cwd inside it, with a poisoned ambient git environment."""
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "a@b.c")
    _git(tmp_path, "config", "user.name", "t")
    (tmp_path / "f.txt").write_text("1\n", encoding="utf-8")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "one")
    _git(tmp_path, "branch", "-M", "main")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.repositoryformatversion")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "99")
    return tmp_path


def test_precommit_reads_staged_files_and_content(repo):
    (repo / "g.txt").write_text("staged\n", encoding="utf-8")
    subprocess.run(["git", "add", "g.txt"], check=True, env=isolated_git_env())

    assert get_staged_files() == ["g.txt"]
    assert get_file_content("g.txt") == "staged\n"


def test_evolution_miner_reads_the_log(repo):
    assert miner_run_git(str(repo), "log", "--format=%s").strip() == "one"


def test_branch_metrics_reads_the_head_ref(repo):
    collector = BranchMetricsCollector(repo_path=str(repo))

    out, code = asyncio.run(collector._run_git_cmd("rev-parse", "--abbrev-ref", "HEAD"))

    assert (out, code) == ("main", 0)


def test_promoter_git_commit_succeeds_and_failure_raises(repo):
    (repo / "g.txt").write_text("promoted\n", encoding="utf-8")

    async def commit_then_fail():
        await _run_git_must_succeed("-C", str(repo), "add", "g.txt")
        await _run_git_must_succeed("-C", str(repo), "commit", "-qm", "two")
        await _run_git_must_succeed("-C", str(repo), "commit", "-qm", "nothing left to commit")

    with pytest.raises(RuntimeError, match="Command git failed"):
        asyncio.run(commit_then_fail())
    assert _git(repo, "log", "-1", "--format=%s") == "two"


def test_release_workspace_removes_the_worktree_and_branch(repo):
    workspace = repo / ".task-workspaces" / "task-t16218"
    _git(repo, "worktree", "add", "-b", "task-t16218", str(workspace))

    release_workspace("t16218", repo_root=repo)

    assert not workspace.exists()
    assert _git(repo, "branch", "--list", "task-t16218") == ""
