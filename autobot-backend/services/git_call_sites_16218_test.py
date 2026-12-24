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
import fcntl
import importlib.util
import os
import subprocess
import threading
from pathlib import Path

import pytest

import autobot_shared.git_probe as git_probe
import services.task_workspace as task_workspace
from api.analytics_precommit import get_file_content, get_staged_files
from autobot_shared.isolated_git import isolated_git_env
from autobot_shared.paths import GIT_IDENTITY_VARS
from services.task_workspace import release_workspace
from skills.promoter import _run_git_must_succeed
from utils.branch_metrics import BranchMetricsCollector


def _real_miner():
    """The real ``code_evolution_miner``, loaded under its own name (#23531).

    ``conftest.py`` stubs ``code_intelligence.code_evolution_miner``; a plain import binds a MagicMock whenever
    ``code_intelligence/conftest.py`` (which real-loads it) is not collected with this file. Loading it by path
    leaves the shared stub alone and gives these tests the code they claim to run.
    """
    path = Path(__file__).resolve().parents[1] / "code_intelligence" / "code_evolution_miner.py"
    spec = importlib.util.spec_from_file_location("code_evolution_miner_real_23531", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_MINER = _real_miner()
miner_run_git = _MINER._run_git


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
    _git(tmp_path, "config", "commit.gpgsign", "false")  # start_git drops GIT_CONFIG_*; keep a global signing key out
    _git(tmp_path, "config", "tag.gpgsign", "false")
    (tmp_path / "no-hooks").mkdir()  # a host-global core.hooksPath must not reach start_git, which drops GIT_CONFIG_*
    _git(tmp_path, "config", "core.hooksPath", str(tmp_path / "no-hooks"))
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


def test_promoter_commit_keeps_an_env_supplied_identity_over_the_repo_config(repo, monkeypatch):
    """The strict start drops GIT_CONFIG_*, never who authors: an exported identity still signs the commit (#16218)."""

    async def add_and_commit(name: str):
        await _run_git_must_succeed("-C", str(repo), "add", f"{name}.txt")
        await _run_git_must_succeed("-C", str(repo), "commit", "-qm", name)

    def commit(name: str):
        (repo / f"{name}.txt").write_text(f"{name}\n", encoding="utf-8")
        asyncio.run(add_and_commit(name))

    for name in GIT_IDENTITY_VARS:
        monkeypatch.delenv(name, raising=False)  # a runner's own export must not decide the contrast
    commit("config")  # the contrast: nothing exported, so the repo's configured identity signs it
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", f"env-{role.lower()}")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", f"{role.lower()}@env.example")
    commit("exported")

    signed = _git(repo, "log", "-2", "--format=%s|%an|%ae|%cn|%ce").splitlines()
    assert signed == [
        "exported|env-author|author@env.example|env-committer|committer@env.example",
        "config|t|a@b.c|t|a@b.c",
    ]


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


def _timing_out_after_real_add(real_run_git, state: list[int]):
    """A run_git whose first `worktree add` really creates the worktree, then reports the timeout."""

    def run(argv, **kwargs):
        done = real_run_git(argv, **kwargs)
        if argv[1] == "add" and not state:
            state.append(1)
            raise subprocess.TimeoutExpired(["git", *argv], 0.1)
        return done

    return run


def test_a_real_allocation_whose_add_timed_out_is_recreated_by_the_retry(repo, monkeypatch):
    """Contrast with the fakes: the path this allocation created is removed so the real retry succeeds."""
    workspace = repo / ".task-workspaces" / "task-t23"
    monkeypatch.setattr(task_workspace, "_fetched_base_ref", lambda root: None)
    monkeypatch.setattr(task_workspace, "run_git", _timing_out_after_real_add(task_workspace.run_git, []))
    with pytest.raises(subprocess.TimeoutExpired):
        task_workspace._git_add_worktree(repo, workspace, "task-t23")
    assert not workspace.exists()

    task_workspace._git_add_worktree(repo, workspace, "task-t23")
    assert (workspace / "f.txt").exists()


@pytest.mark.parametrize("marker", [None, ".workspace-meta.json", ".active-lock"])
def test_an_add_timeout_never_removes_a_worktree_another_allocation_owns(repo, monkeypatch, marker):
    """#22435: a path that was there before the add (or carries another allocation's metadata or lock) is kept."""
    workspace = repo / ".task-workspaces" / "task-t24"
    _git(repo, "worktree", "add", "-b", "task-t24", str(workspace))
    (workspace / "uncommitted.txt").write_text("work", encoding="utf-8")
    if marker:
        (workspace / marker).write_text("{}", encoding="utf-8")
    real_run_git = task_workspace.run_git

    def timing_out(argv, **kwargs):
        if argv[1] == "add":
            raise subprocess.TimeoutExpired(["git", *argv], 0.1)
        return real_run_git(argv, **kwargs)

    monkeypatch.setattr(task_workspace, "_fetched_base_ref", lambda root: None)
    monkeypatch.setattr(task_workspace, "run_git", timing_out)
    with pytest.raises(subprocess.TimeoutExpired):
        task_workspace._git_add_worktree(repo, workspace, "task-t24")
    assert (workspace / "uncommitted.txt").read_text(encoding="utf-8") == "work"


def test_a_marked_path_this_allocation_created_is_still_not_forced_off_disk(repo, monkeypatch):
    """Contrast: the path did not exist before the add, but a concurrent allocation has since marked it: keep it."""
    workspace = repo / ".task-workspaces" / "task-t25"
    monkeypatch.setattr(task_workspace, "_fetched_base_ref", lambda root: None)
    real_run_git = task_workspace.run_git

    def add_then_foreign_marker(argv, **kwargs):
        done = real_run_git(argv, **kwargs)
        if argv[1] == "add":
            (workspace / ".workspace-meta.json").write_text("{}", encoding="utf-8")
            raise subprocess.TimeoutExpired(["git", *argv], 0.1)
        return done

    monkeypatch.setattr(task_workspace, "run_git", add_then_foreign_marker)
    with pytest.raises(subprocess.TimeoutExpired):
        task_workspace._git_add_worktree(repo, workspace, "task-t25")
    assert workspace.exists()


def test_concurrent_allocations_of_one_task_create_the_worktree_once(repo, monkeypatch):
    """#22435: the second allocation waits on the per-task guard and resumes the first's worktree."""
    import threading

    monkeypatch.setattr(task_workspace, "_fetched_base_ref", lambda root: None)
    adds: list[str] = []
    inside, proceed = threading.Event(), threading.Event()
    real_add = task_workspace._git_add_worktree

    def slow_add(root, workspace_dir, branch):
        adds.append(branch)
        inside.set()
        proceed.wait(5)
        real_add(root, workspace_dir, branch)

    monkeypatch.setattr(task_workspace, "_git_add_worktree", slow_add)
    results: list[task_workspace.WorktreeInfo] = []

    def allocate():
        results.append(task_workspace.allocate("t26", "agent", repo_root=repo))

    first = threading.Thread(target=allocate)
    first.start()
    assert inside.wait(5)
    second = threading.Thread(target=allocate)
    second.start()
    second.join(0.5)
    assert second.is_alive(), "the second allocation must wait for the first one's add"
    proceed.set()
    first.join(10)
    second.join(10)
    assert adds == ["task-t26"]
    assert sorted(r.is_new for r in results) == [False, True]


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

    git_env = _MINER.git_env

    seen: list[dict] = []

    class _CapturingPopen:
        """The seam both ``subprocess.run`` and ``run_git``'s own session spawn go through: ``Popen``."""

        returncode = 0

        def __init__(self, argv, **kwargs):
            seen.append(kwargs["env"])
            self.args = argv

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def communicate(self, *_args, **_kwargs):
            return "", ""

        def poll(self):
            return 0

    monkeypatch.setenv("GIT_DIR", "/somewhere/else")
    monkeypatch.setattr(git_probe.subprocess, "Popen", _CapturingPopen)
    miner_run_git(str(tmp_path), "log", "-1")

    assert seen == [git_env()] and "GIT_DIR" not in seen[0]


def _allocated(repo, monkeypatch, task_id):
    monkeypatch.setattr(task_workspace, "_fetched_base_ref", lambda root: None)
    task_workspace.allocate(task_id, "agent", repo_root=repo)
    return repo / ".task-workspaces" / f".alloc-{task_id}.lock"


def test_release_removes_the_tasks_allocation_guard_file(repo, monkeypatch):
    """#22435: the per-task ``.alloc-<id>.lock`` does not accumulate in the workspace base after a release."""
    lock = _allocated(repo, monkeypatch, "t27")
    assert lock.exists()
    release_workspace("t27", repo_root=repo)
    assert not lock.exists()


def test_release_leaves_an_allocation_guard_file_an_allocation_holds(repo, monkeypatch):
    """Contrast: a held guard (an allocation in progress) is left, so a waiter's lock stays the live one."""
    lock = _allocated(repo, monkeypatch, "t28")
    fd = os.open(str(lock), os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        release_workspace("t28", repo_root=repo)
        assert lock.exists()
    finally:
        os.close(fd)
    release_workspace("t28", repo_root=repo)  # nothing to remove from git now, the guard is free
    assert not lock.exists()


def test_a_waiter_on_a_removed_guard_file_locks_the_new_one(repo, monkeypatch):
    """A waiter blocked on a file unlinked meanwhile drops it and ends up holding the replacement's inode."""
    lock = repo / "g.lock"
    first, held = task_workspace._lock_file(lock, True)
    assert held
    opened_original = threading.Event()
    real_flock = fcntl.flock

    def flock_after_open(fd, operation):
        opened_original.set()  # the waiter has already opened the ORIGINAL inode when it reaches flock
        return real_flock(fd, operation)

    monkeypatch.setattr(task_workspace.fcntl, "flock", flock_after_open)
    result: list[tuple[int, bool, int]] = []

    def wait_for_the_guard() -> None:
        fd, acquired = task_workspace._lock_file(lock, True)
        result.append((fd, acquired, os.fstat(fd).st_ino))

    waiter = threading.Thread(target=wait_for_the_guard)
    waiter.start()
    assert opened_original.wait(timeout=10)
    original_inode = os.fstat(first).st_ino
    lock.unlink()
    lock.touch()
    replacement_inode = lock.stat().st_ino
    assert replacement_inode != original_inode
    os.close(first)  # releases the original's flock; the waiter now acquires the unlinked file
    waiter.join(timeout=10)
    assert not waiter.is_alive()
    fd, acquired, inode = result[0]
    try:
        assert acquired and inode == replacement_inode
    finally:
        os.close(fd)


def test_a_pre_existing_directory_after_an_add_timeout_is_kept_and_the_next_allocate_fails(repo, monkeypatch):
    """The documented limit of ``_discard_failed_allocation``: a directory with no metadata is recovered by hand."""
    workspace = repo / ".task-workspaces" / "task-t29"
    workspace.mkdir(parents=True)
    (workspace / "keep.txt").write_text("work", encoding="utf-8")
    real_run_git = task_workspace.run_git

    def timing_out(argv, **kwargs):
        if argv[1] == "add":
            raise subprocess.TimeoutExpired(["git", *argv], 0.1)
        return real_run_git(argv, **kwargs)

    monkeypatch.setattr(task_workspace, "_fetched_base_ref", lambda root: None)
    monkeypatch.setattr(task_workspace, "run_git", timing_out)
    with pytest.raises(subprocess.TimeoutExpired):
        task_workspace.allocate("t29", "agent", repo_root=repo)
    monkeypatch.setattr(task_workspace, "run_git", real_run_git)
    with pytest.raises(subprocess.CalledProcessError):  # the retry is refused by git, not recovered
        task_workspace.allocate("t29", "agent", repo_root=repo)
    assert (workspace / "keep.txt").read_text(encoding="utf-8") == "work"
    assert not (workspace / ".workspace-meta.json").exists()


class _HungGit:
    """A git whose ``communicate`` never completes; records that it was killed."""

    returncode = None
    pid = 0

    async def communicate(self):
        await asyncio.Event().wait()


@pytest.fixture
def hung_git(monkeypatch):
    """Tiny probe timeout, recorded kills, warnings and group flags; returns (killed, warnings, groups)."""
    killed, warnings, groups = [], [], []

    async def fake_kill(proc, **kwargs):
        killed.append(proc)
        groups.append(kwargs.get("process_group", False))

    async def fake_start(*argv, **kwargs):
        return _HungGit()

    monkeypatch.setattr(git_probe, "GIT_PROBE_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr("autobot_shared.subprocess_reap.kill_and_reap", fake_kill)  # git_probe imports it lazily
    monkeypatch.setattr(git_probe.logger, "warning", lambda msg, *a: warnings.append(msg % a))
    monkeypatch.setattr("skills.promoter.start_git", fake_start)
    monkeypatch.setattr("utils.branch_metrics.start_git", fake_start)
    return killed, warnings, groups


def test_a_hung_promoter_git_is_killed_logged_and_raised(hung_git):
    killed, warnings, _ = hung_git

    with pytest.raises(RuntimeError, match="git commit timed out"):
        asyncio.run(_run_git_must_succeed("-C", "/repo", "commit", "-m", "x"))

    assert len(killed) == 1
    assert any("git commit timed out" in w for w in warnings)


def test_a_hung_branch_metrics_git_is_killed_logged_and_fails_softly(hung_git):
    killed, warnings, _ = hung_git
    collector = BranchMetricsCollector(repo_path="/repo")

    result = asyncio.run(collector._run_git_cmd("rev-list", "--count", "main..x"))

    assert result == ("", 1)
    assert len(killed) == 1
    assert any("git rev-list timed out" in w for w in warnings)


def test_a_cancelled_git_wait_kills_the_git_and_stays_cancelled(hung_git):
    killed, warnings, _ = hung_git
    proc = _HungGit()

    async def cancel_mid_wait():
        task = asyncio.ensure_future(git_probe.communicate_git(proc, "fetch", timeout=60))
        await asyncio.sleep(0)  # let the wait start before cancelling it
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel_mid_wait())

    assert killed == [proc]
    assert not warnings  # a cancellation is not a timeout


def test_a_git_started_in_its_own_session_is_stopped_as_a_group(hung_git, monkeypatch):
    """A timeout signals the whole group of a session-leading git (the default), only the git otherwise."""

    async def fake_exec(*argv, **kwargs):
        return _HungGit()

    monkeypatch.setattr(git_probe.asyncio, "create_subprocess_exec", fake_exec)

    async def time_out(**start_kwargs):
        proc = await git_probe.start_git("fetch", **start_kwargs)
        with pytest.raises(asyncio.TimeoutError):
            await git_probe.communicate_git(proc, "fetch")

    asyncio.run(time_out())  # the default, as run_git: its own session
    asyncio.run(time_out(start_new_session=False))

    assert hung_git[2] == [True, False]
