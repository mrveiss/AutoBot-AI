# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#16218: the former hand-rolled git call sites run through the canonical ``git_probe`` helpers.

Each test runs the real call against a real repository while the ambient environment carries
``GIT_CONFIG_*`` that makes git refuse to run (``core.bare=invalidboolean`` is a checked config value, so
every command exits 128 while it is set). The
ambient four-variable scrub leaves those in place; the strict scrub ``run_git`` / ``start_git``
apply removes them, so the call still works.
"""

import asyncio
import subprocess
from pathlib import Path

import pytest

import services.task_workspace as task_workspace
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
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.bare")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "invalidboolean")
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


@pytest.mark.parametrize("existing_branch", [False, True])
def test_a_worktree_add_that_times_out_fails_the_allocation_with_its_own_timeout(repo, monkeypatch, existing_branch):
    """`git worktree add` gets the workspace timeout, not the probe's, and a timeout is raised, not swallowed."""
    seen: list[float] = []

    def fake_run_git(argv, *, timeout=None, **kwargs):
        if argv[1] != "add":  # the recovery's remove/prune is covered by its own test below
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        seen.append(timeout)
        if existing_branch and len(seen) == 1:
            raise subprocess.CalledProcessError(255, ["git", *argv], stderr="a branch named 'x' already exists")
        raise subprocess.TimeoutExpired(["git", *argv], timeout)

    monkeypatch.setattr(task_workspace, "run_git", fake_run_git)
    monkeypatch.setattr(task_workspace, "_fetched_base_ref", lambda root: None)

    with pytest.raises(subprocess.TimeoutExpired):
        task_workspace._git_add_worktree(repo, repo / ".task-workspaces" / "task-t", "task-t")
    assert seen == [task_workspace._WORKTREE_GIT_TIMEOUT_SECONDS] * (2 if existing_branch else 1)


@pytest.mark.parametrize("existing_branch", [False, True])
def test_an_add_timeout_discards_only_the_failed_allocations_own_path_so_a_retry_recovers(
    repo, monkeypatch, existing_branch
):
    """A timed-out add leaves a registered path with no metadata; remove that exact path, prune, touch nothing else."""
    workspace = repo / ".task-workspaces" / "task-t"
    calls: list[list[str]] = []
    # Without an existing branch the first add times out; with one, the first add reports it and the second times out.
    timing_out_add = 2 if existing_branch else 1

    def fake_run_git(argv, *, timeout=None, **kwargs):
        calls.append(list(argv))
        if argv[1] != "add":
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        if sum(c[1] == "add" for c in calls) < timing_out_add:
            raise subprocess.CalledProcessError(255, ["git", *argv], stderr="a branch named 'x' already exists")
        raise subprocess.TimeoutExpired(["git", *argv], timeout)

    monkeypatch.setattr(task_workspace, "run_git", fake_run_git)
    monkeypatch.setattr(task_workspace, "_fetched_base_ref", lambda root: None)

    with pytest.raises(subprocess.TimeoutExpired):
        task_workspace._git_add_worktree(repo, workspace, "task-t")

    assert calls[-2:] == [["worktree", "remove", "--force", str(workspace)], ["worktree", "prune"]]
    assert not any(c[0] == "branch" for c in calls)


def test_a_real_allocation_whose_add_timed_out_is_recreated_by_the_retry(repo, monkeypatch):
    """Contrast with the fakes: a registered, metadata-less worktree is removed so the real retry succeeds."""
    workspace = repo / ".task-workspaces" / "task-t23"
    _git(repo, "worktree", "add", "-b", "task-t23", str(workspace))
    real_run_git = task_workspace.run_git
    state: list[int] = []

    def timing_out_once(argv, **kwargs):
        if argv[1] == "add" and not state:
            state.append(1)
            raise subprocess.TimeoutExpired(["git", *argv], 0.1)
        return real_run_git(argv, **kwargs)

    monkeypatch.setattr(task_workspace, "_fetched_base_ref", lambda root: None)
    monkeypatch.setattr(task_workspace, "run_git", timing_out_once)
    with pytest.raises(subprocess.TimeoutExpired):
        task_workspace._git_add_worktree(repo, workspace, "task-t23")
    assert not workspace.exists()

    task_workspace._git_add_worktree(repo, workspace, "task-t23")
    assert (workspace / "f.txt").exists()


def test_a_branch_delete_timeout_after_a_successful_removal_does_not_fail_the_release(repo, monkeypatch):
    """The worktree is already gone: the branch step is best-effort and runs under the workspace timeout."""
    workspace = repo / ".task-workspaces" / "task-t22"
    workspace.mkdir(parents=True)
    seen: dict[str, float] = {}

    def fake_run_git(argv, *, timeout=None, **kwargs):
        seen[argv[0]] = timeout
        if argv[0] == "branch":
            raise subprocess.TimeoutExpired(["git", *argv], timeout)
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(task_workspace, "run_git", fake_run_git)

    release_workspace("t22", repo_root=repo, keep_on_failure=False)

    assert seen["branch"] == task_workspace._WORKTREE_GIT_TIMEOUT_SECONDS


def test_a_removal_timeout_still_fails_the_release(repo, monkeypatch):
    """Contrast: when the worktree removal itself fails, the error still propagates."""
    (repo / ".task-workspaces" / "task-t22b").mkdir(parents=True)

    def fake_run_git(argv, *, timeout=None, **kwargs):
        raise subprocess.TimeoutExpired(["git", *argv], timeout)

    monkeypatch.setattr(task_workspace, "run_git", fake_run_git)

    with pytest.raises(subprocess.TimeoutExpired):
        release_workspace("t22b", repo_root=repo, keep_on_failure=False)


def test_the_miners_run_git_hands_git_exactly_its_git_env_rule(monkeypatch, tmp_path):
    """``_run_git`` no longer passes ``git_env()`` itself; what ``run_git`` applies must equal it.

    ``co_change_test`` pins the rule on ``git_env()``; this pins that the call really gets it.
    """
    import autobot_shared.git_probe as git_probe
    from code_intelligence.code_evolution_miner import git_env

    seen: list[dict] = []

    def capture(argv, **kwargs):
        seen.append(kwargs["env"])
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setenv("GIT_DIR", "/somewhere/else")
    monkeypatch.setattr(git_probe.subprocess, "run", capture)
    miner_run_git(str(tmp_path), "log", "-1")

    assert seen == [git_env()] and "GIT_DIR" not in seen[0]
