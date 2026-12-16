# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Per-task git worktree workspace allocation for code-writing agents (GH#6471).

Allocates an isolated git worktree per task under .task-workspaces/task-{id}/
so concurrent agents never share working-tree state.  Subsequent heartbeats
on the same task resume into the existing worktree.

Key functions:
  allocate(task_id, agent_id)   – create or resume a worktree
  release_workspace(task_id)              – remove the worktree when a task closes
  release_for_task(task_id, session) – async hook: clear workspace_dir + release on task close (MVA-1152)
  cleanup_stale(max_age_days)   – Celery beat hook to evict aged workspaces
"""

import asyncio
import fcntl
import json
import os
import subprocess
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

from autobot_shared.after_commit import defer_until_commit
from autobot_shared.env_utils import env_int_clamped
from autobot_shared.git_probe import run_git
from autobot_shared.logging_manager import get_logger
from autobot_shared.time_utils import utc_timestamp
from services.task_workspace_common import validate_task_id

logger = get_logger(__name__)

# Allow deployment-specific override so production installs that deploy only
# autobot-backend/ to /opt/autobot/ can point at the real git repository root
# (GH#6471 blocker 3 — _REPO_ROOT resolves to non-git dir on Ansible targets).
_REPO_ROOT = Path(os.environ.get("AUTOBOT_WORKSPACE_REPO_ROOT") or Path(__file__).resolve().parent.parent.parent)
_WORKSPACE_BASE_NAME = ".task-workspaces"
_META_FILENAME = ".workspace-meta.json"
_ACTIVE_LOCK_FILENAME = ".active-lock"
# GH#11059: an flock-backed guard file serialises "mark active" (resume/create)
# against "check-and-evict" (cleanup/limit) across processes — the Celery-beat
# cleanup worker and the request-handler resume path run in different processes.
_GUARD_LOCK_FILENAME = ".wt-guard"
_MAX_WORKTREES_PER_AGENT = 5
# The ref every new workspace branches from (#15938). Env-var backed, never a
# literal at the call site. Without an explicit start point `git worktree add`
# branches from the main tree's HEAD, so a workspace inherits whatever that tree
# had last fetched -- and a stale base makes "is this already done?" answer NO
# when the truth is yes, which costs a whole session's work and never looks like
# a mistake while it is happening.
_WORKSPACE_BASE_REF = os.environ.get("AUTOBOT_WORKSPACE_BASE_REF") or "origin/main"
# #16218: `git worktree add`/`remove` check out or delete a whole tree, which on a large repository outlasts
# run_git's probe timeout (AUTOBOT_GIT_PROBE_TIMEOUT_SECONDS). Bounded, never unbounded: a hung git must not
# hold an allocation forever. Registered in env_registry_task_workspace.
_WORKTREE_GIT_TIMEOUT_SECONDS = env_int_clamped("AUTOBOT_WORKSPACE_GIT_TIMEOUT_SECONDS", 600, 30, 3600)


def _lock_file(path: Path, blocking: bool) -> tuple[int, bool]:
    """Open and ``flock`` *path*: (fd, acquired). A file unlinked while we waited (``_remove_alloc_lock``) is
    reopened: else two allocations would lock two different files at one path and both create the worktree."""
    while True:
        fd = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        except OSError:
            if blocking:
                os.close(fd)
                raise
            return fd, False
        try:
            if os.stat(str(path)).st_ino == os.fstat(fd).st_ino:
                return fd, True
        except FileNotFoundError:
            pass
        os.close(fd)  # closing drops the flock


@contextmanager
def _worktree_guard(
    workspace_dir: Path, *, blocking: bool = True, lock_name: str = _GUARD_LOCK_FILENAME
) -> Iterator[bool]:
    """Hold a cross-process exclusive ``flock`` on a per-worktree guard file.

    Serialises a resume/create's ``.active-lock`` touch against a cleanup/limit
    eviction so a just-resumed worktree can never be force-evicted in the TOCTOU
    window (GH#11059). Yields ``True`` while the lock is held. With
    ``blocking=False`` it yields ``False`` (instead of raising) when another
    holder — a resume in progress — already owns the guard. *lock_name* picks another guard file in the directory:
    ``allocate`` serialises the creation of one task's worktree on a per-task file in the workspace base (#22435).
    """
    fd, acquired = _lock_file(workspace_dir / lock_name, blocking)
    try:
        yield acquired
    finally:
        if acquired:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(fd)


@dataclass
class WorktreeInfo:
    """Metadata for a git-worktree task workspace.

    GH#11699: renamed from ``WorkspaceInfo`` to disambiguate from the
    docker-container ``WorkspaceInfo`` in ``services.docker_task_workspace``.
    """

    task_id: str
    agent_id: str
    worktree_path: str
    branch: str
    is_new: bool
    created_at: str  # ISO-8601 UTC


def _resume_existing(task_id: str, agent_id: str, workspace_dir: Path, branch: str) -> Optional[WorktreeInfo]:
    """The resume path: the existing workspace for *task_id* marked active, or None when there is none to resume."""
    meta_file = workspace_dir / _META_FILENAME
    if not (workspace_dir.exists() and meta_file.exists()):
        return None
    try:
        # Mark active UNDER the guard so a concurrent cleanup/eviction can't
        # remove this worktree between our touch and its check (GH#11059).
        with _worktree_guard(workspace_dir):
            # Re-check under the guard: an eviction may have removed the
            # worktree between the exists() check above and the lock.
            if not (workspace_dir.exists() and meta_file.exists()):
                raise FileNotFoundError(str(workspace_dir))
            with meta_file.open() as fh:
                meta = json.load(fh)
            (workspace_dir / _ACTIVE_LOCK_FILENAME).touch()
    except (json.JSONDecodeError, OSError):
        return None  # the caller re-creates
    logger.info("Resuming existing workspace for task=%s at %s", task_id, workspace_dir)
    return WorktreeInfo(
        task_id=task_id,
        agent_id=agent_id,
        worktree_path=str(workspace_dir),
        branch=branch,
        is_new=False,
        created_at=meta.get("created_at", ""),
    )


def allocate(
    task_id: str,
    agent_id: str,
    repo_root: Optional[Path] = None,
    max_per_agent: int = _MAX_WORKTREES_PER_AGENT,
) -> WorktreeInfo:
    """
    Allocate or resume a worktree for task_id.

    Creates .task-workspaces/task-{task_id}/ on branch task-{task_id}.
    If the directory and metadata already exist the existing workspace is
    returned (resume path — idempotent).  Enforces max_per_agent by evicting
    the oldest worktree for this agent when the limit would be exceeded.

    Raises ValueError if task_id is not a safe identifier.
    """
    validate_task_id(task_id)
    root = repo_root or _REPO_ROOT
    workspace_base = root / _WORKSPACE_BASE_NAME
    workspace_dir = workspace_base / f"task-{task_id}"
    branch = f"task-{task_id}"

    resumed = _resume_existing(task_id, agent_id, workspace_dir, branch)
    if resumed is not None:
        return resumed

    workspace_base.mkdir(parents=True, exist_ok=True)
    # One creation per task at a time (#22435): a second allocation waits here, then resumes what the first made
    # instead of racing it into `git worktree add` (whose timeout recovery would remove the other's worktree).
    with _worktree_guard(workspace_base, lock_name=f".alloc-{task_id}.lock"):
        resumed = _resume_existing(task_id, agent_id, workspace_dir, branch)
        if resumed is not None:
            return resumed
        _enforce_limit(agent_id, max_per_agent, root)
        created_at = utc_timestamp()
        _git_add_worktree(root, workspace_dir, branch)
        meta = {"task_id": task_id, "agent_id": agent_id, "created_at": created_at, "branch": branch}
        (workspace_dir / _META_FILENAME).write_text(json.dumps(meta, indent=2), encoding="utf-8")
        with _worktree_guard(workspace_dir):  # GH#11059: mark active under the guard
            (workspace_dir / _ACTIVE_LOCK_FILENAME).touch()

    logger.info(
        "Allocated new workspace for task=%s agent=%s at %s",
        task_id,
        agent_id,
        workspace_dir,
    )
    return WorktreeInfo(
        task_id=task_id,
        agent_id=agent_id,
        worktree_path=str(workspace_dir),
        branch=branch,
        is_new=True,
        created_at=created_at,
    )


def release_workspace(
    task_id: str,
    repo_root: Optional[Path] = None,
    keep_on_failure: bool = False,
    force_branch: bool = True,
) -> None:
    """
    Remove the worktree for task_id.

    Deletes the branch as well unless it has unpushed commits.  When
    keep_on_failure is True the worktree is left in place for inspection
    and only a warning is logged on error.

    ``force_branch`` controls the branch delete: ``True`` (explicit release)
    uses ``git branch -D`` (force); ``False`` (automatic cleanup/eviction) uses
    ``git branch -d``, which refuses to drop a branch with unmerged commits so
    an aged-out worktree can never silently destroy committed-but-unmerged work
    (GH#11059).

    Raises ValueError if task_id is not a safe identifier.
    """
    validate_task_id(task_id)
    root = repo_root or _REPO_ROOT
    workspace_dir = root / _WORKSPACE_BASE_NAME / f"task-{task_id}"
    if not workspace_dir.exists():
        logger.debug("No workspace to release for task=%s", task_id)
    elif not _release_existing(root, workspace_dir, task_id, keep_on_failure, force_branch):
        return
    _remove_alloc_lock(workspace_dir.parent, task_id)


def _release_existing(root: Path, workspace_dir: Path, task_id: str, keep_on_failure: bool, force_branch: bool) -> bool:
    """Remove an existing task worktree and its branch; False = the worktree was kept (``keep_on_failure``)."""
    # Clear the active-lock first, so a worktree kept after a failed removal can still be evicted later.
    (workspace_dir / _ACTIVE_LOCK_FILENAME).unlink(missing_ok=True)
    if not _remove_task_worktree(root, workspace_dir, task_id, keep_on_failure):
        return False
    _delete_task_branch(root, f"task-{task_id}", force_branch)
    logger.info("Released workspace for task=%s", task_id)
    return True


def _remove_alloc_lock(workspace_base: Path, task_id: str) -> None:
    """Delete the task's creation guard file unless an allocation holds it (the non-blocking flock fails)."""
    lock = workspace_base / f".alloc-{task_id}.lock"
    try:
        fd = os.open(str(lock), os.O_RDWR)
    except FileNotFoundError:
        return
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            logger.debug("Allocation guard %s is held: left in place", lock)
            return
        with suppress(FileNotFoundError):
            if os.stat(str(lock)).st_ino == os.fstat(fd).st_ino:  # else a replacement guard: an allocation's, kept
                lock.unlink(missing_ok=True)
    finally:
        os.close(fd)


def _remove_task_worktree(root: Path, workspace_dir: Path, task_id: str, keep_on_failure: bool) -> bool:
    """``git worktree remove --force`` on this task's tree; False when it failed and *keep_on_failure* holds."""
    try:
        # #15246/#16218: run_git scrubs every GIT_* variable -- an inherited GIT_DIR overrides cwd
        # and would act on the WRONG repository (worktree removal AND the branch delete after it).
        run_git(
            ["worktree", "remove", "--force", str(workspace_dir)],
            cwd=str(root),
            timeout=_WORKTREE_GIT_TIMEOUT_SECONDS,
            check=True,
        )
        return True
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        msg = f"Failed to remove worktree for task={task_id}: {exc.stderr or exc}"
        if not keep_on_failure:
            logger.error(msg)
            raise
        logger.warning(msg)
        return False


def _delete_task_branch(root: Path, branch: str, force_branch: bool) -> None:
    """Best-effort branch deletion after a successful worktree removal; its failure never fails the release.

    A refusal (branch pushed / not found / unmerged under ``-d``) and a timeout are both logged: the worktree
    is already gone, so reporting them as "Failed to remove worktree" would raise for a release that worked
    and a retry would return early on the absent directory without retrying the branch (#22435).
    Cleanup/eviction passes ``force_branch=False`` -> ``-d`` keeps a branch with unmerged commits (GH#11059).
    """
    try:
        run_git(
            ["branch", "-D" if force_branch else "-d", branch],
            cwd=str(root),
            timeout=_WORKTREE_GIT_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        logger.warning(
            "git branch delete timed out after %ss for branch=%s; left in place", _WORKTREE_GIT_TIMEOUT_SECONDS, branch
        )


def cleanup_stale(
    max_age_days: int = 7,
    repo_root: Optional[Path] = None,
) -> list[str]:
    """
    Remove task worktrees older than max_age_days.

    Reads each .workspace-meta.json to determine age; falls back to directory
    mtime when metadata is absent or corrupt.  Returns list of cleaned task IDs.
    """
    root = repo_root or _REPO_ROOT
    workspace_base = root / _WORKSPACE_BASE_NAME
    if not workspace_base.exists():
        return []

    cutoff = datetime.now(timezone.utc).timestamp() - max_age_days * 86_400
    cleaned: list[str] = []

    for entry in workspace_base.iterdir():
        if not entry.is_dir() or not entry.name.startswith("task-"):
            continue

        age_ts: float | None = None
        meta_file = entry / _META_FILENAME
        if meta_file.exists():
            try:
                with meta_file.open() as fh:
                    meta = json.load(fh)
                age_ts = datetime.fromisoformat(meta["created_at"]).timestamp()
            except (json.JSONDecodeError, KeyError, ValueError):
                pass

        if age_ts is None:
            age_ts = entry.stat().st_mtime

        if age_ts > cutoff:
            continue  # too young

        task_id = entry.name[len("task-") :]
        try:
            # Guard the check-and-evict so a resume that touches .active-lock in
            # the TOCTOU window is respected: skip if a resume holds the guard, or
            # if .active-lock appeared once we hold it (GH#11059).
            with _worktree_guard(entry, blocking=False) as guarded:
                if not guarded or (entry / _ACTIVE_LOCK_FILENAME).exists():
                    logger.debug("Skipping in-use workspace task=%s during stale cleanup", task_id)
                    continue
                release_workspace(task_id, root, keep_on_failure=True, force_branch=False)
                cleaned.append(task_id)
        except Exception as exc:
            logger.warning("Stale cleanup failed for task=%s: %s", task_id, exc)

    logger.info("Stale workspace cleanup: removed %d worktrees", len(cleaned))
    return cleaned


async def release_for_task(
    task_id: str,
    session: Any,
    repo_root: Optional[Path] = None,
) -> None:
    """
    Clear AgentRuntimeState.workspace_dir and remove the git worktree (MVA-1152).

    Called on task completion or cancellation so worktrees are reclaimed promptly
    instead of waiting for the nightly Celery sweep (GH#6471 follow-up).

    Steps:
      1. Locate the AgentRuntimeState row whose current_task_id matches task_id.
      2. Null out workspace_dir and flush within the caller's transaction.
      3. Run the filesystem release (git worktree remove) in a thread-pool executor, once the caller's
         transaction commits: a rollback keeps the row naming the workspace, so the directory must still be there.

    Best-effort: any error is logged as a warning and swallowed so the caller's
    status transition is never blocked by workspace cleanup.
    """
    try:
        from sqlalchemy import select  # local import — avoids heavy dep at module load

        from models.heartbeat import AgentRuntimeState

        result = await session.execute(select(AgentRuntimeState).where(AgentRuntimeState.current_task_id == task_id))
        state = result.scalar_one_or_none()
        if state is None or state.workspace_dir is None:
            return

        state.workspace_dir = None
        await session.flush()

        task = defer_until_commit(session, lambda: _remove_worktree(task_id, repo_root), f"remove worktree {task_id}")
        if task is not None:  # a session-less caller has no commit to wait for: the removal started at once
            await task
    except Exception:
        logger.warning("release_for_task failed for task=%s", task_id, exc_info=True)


async def _remove_worktree(task_id: str, repo_root: Optional[Path]) -> None:
    """The filesystem half of :func:`release_for_task`, off the event loop."""
    await asyncio.get_running_loop().run_in_executor(
        None, lambda: release_workspace(task_id, repo_root=repo_root, keep_on_failure=True)
    )


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _fetched_base_ref(root: Path) -> str | None:
    """Refresh and return the ref new workspaces branch from, or None (#15938).

    The fetch is best effort: offline, the last-known base is still far better
    than the main tree's HEAD, which is what an absent start point uses. A
    missing ref is different and raises -- branching from an unknown base is the
    defect, and silently falling back to HEAD would restore it while looking
    like success.

    **A repository with no remotes is not that case.** Returning None there is a
    real answer, not a fallback: with no remote there is no base to be stale
    against, so HEAD is the only base that exists. The distinction is what keeps
    the guard meaningful -- a remote that IS configured with the ref missing is
    still an error, because that is a checkout that should know its base and
    does not. Collapsing the two would either break every local-only repository
    or silently restore the defect for real ones.
    """
    probe = run_git(["remote"], cwd=root)
    if probe.returncode != 0:
        # A `git remote` that FAILS is not "no remotes": both give empty stdout,
        # so reading output alone let a broken checkout take the local-only
        # path and skip the ref check in silence (#16128 review).
        detail = probe.stderr.strip() or "git remote failed with no output"
        raise RuntimeError(f"cannot enumerate remotes in {root}: {detail}")
    if not probe.stdout.strip():
        return None

    remote, _, ref = _WORKSPACE_BASE_REF.partition("/")
    if remote and ref:
        # run_git's strict env, not the ambient scrub: a fetch crosses a
        # transport, where GIT_CONFIG_* could set core.sshCommand (#15783, CWE-15).
        try:
            fetched = run_git(["fetch", "--quiet", remote, ref], cwd=root)
            if fetched.returncode != 0:
                logger.warning("fetch of %s failed in %s: %s", _WORKSPACE_BASE_REF, root, fetched.stderr.strip())
        except subprocess.TimeoutExpired:
            logger.warning("fetch of %s timed out in %s; using the last-known base", _WORKSPACE_BASE_REF, root)
    resolved = run_git(["rev-parse", "--verify", "--quiet", f"{_WORKSPACE_BASE_REF}^{{commit}}"], cwd=root)
    if resolved.returncode != 0:
        raise RuntimeError(
            f"cannot resolve workspace base ref {_WORKSPACE_BASE_REF!r} in {root}; "
            "refusing to branch from the main tree's HEAD, which may be stale "
            "(set AUTOBOT_WORKSPACE_BASE_REF, or fetch the remote)"
        )
    return _WORKSPACE_BASE_REF


def _discard_failed_allocation(root: Path, workspace_dir: Path, *, pre_existing: bool) -> None:
    """After an ``add`` timeout, drop only the path this allocation created so a retry can recreate it.

    A timed-out ``add`` can leave the worktree registered with no metadata file, so the retry neither resumes
    nor adds (the branch and the directory both "already exist"). ``worktree remove --force`` on the exact
    path, then ``prune`` of stale registrations; nothing else (not the branch, not another worktree) is touched.

    A path that existed before the ``add``, or that carries metadata or an active lock, belongs to another
    allocation, whose uncommitted files a forced removal would destroy (#22435): it is left and a warning logged.
    Recovery of such a path is manual: the next ``allocate`` fails with git's "already exists" until an operator
    clears it (pinned in ``git_call_sites_16218_test``).
    """
    if pre_existing or any((workspace_dir / name).exists() for name in (_META_FILENAME, _ACTIVE_LOCK_FILENAME)):
        logger.warning("not discarding %s after the add timeout: it is not this allocation's own path", workspace_dir)
        return
    for argv in (["worktree", "remove", "--force", str(workspace_dir)], ["worktree", "prune"]):
        try:
            done = run_git(argv, cwd=str(root), timeout=_WORKTREE_GIT_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            logger.warning("git %s timed out while discarding the failed allocation at %s", argv[1], workspace_dir)
            continue
        if done.returncode != 0:
            logger.warning("git %s found nothing to discard at %s: %s", argv[1], workspace_dir, done.stderr.strip())


def _git_add_worktree(root: Path, workspace_dir: Path, branch: str) -> None:
    """Run git worktree add, handling pre-existing branch/directory gracefully.

    A timeout (``_WORKTREE_GIT_TIMEOUT_SECONDS``) is logged and re-raised like a failure: the allocation
    fails, and whatever git left behind is the same partial state a failed ``add`` leaves (#16218).
    """
    base_ref = _fetched_base_ref(root)
    pre_existing = workspace_dir.exists()  # a path that is already there is not ours to discard (#22435)
    add_argv = ["worktree", "add", "-b", branch, str(workspace_dir)]
    if base_ref is not None:
        add_argv.append(base_ref)
    try:
        run_git(add_argv, cwd=str(root), timeout=_WORKTREE_GIT_TIMEOUT_SECONDS, check=True)
    except subprocess.TimeoutExpired:
        logger.error("git worktree add timed out after %ss for branch=%s", _WORKTREE_GIT_TIMEOUT_SECONDS, branch)
        _discard_failed_allocation(root, workspace_dir, pre_existing=pre_existing)
        raise
    except subprocess.CalledProcessError as exc:
        if "already exists" not in (exc.stderr or ""):
            logger.error("git worktree add failed for branch=%s: %s", branch, exc.stderr or "")
            raise
        # Branch already exists from a previous partial allocation — reuse it
        _git_add_existing_branch(root, workspace_dir, branch, pre_existing=pre_existing)


def _git_add_existing_branch(root: Path, workspace_dir: Path, branch: str, *, pre_existing: bool) -> None:
    """``git worktree add`` onto a branch that already exists; an already-registered worktree is resumed."""
    try:
        run_git(
            ["worktree", "add", str(workspace_dir), branch],
            cwd=str(root),
            timeout=_WORKTREE_GIT_TIMEOUT_SECONDS,
            check=True,
        )
    except subprocess.TimeoutExpired:
        logger.error("git worktree add timed out after %ss for branch=%s", _WORKTREE_GIT_TIMEOUT_SECONDS, branch)
        _discard_failed_allocation(root, workspace_dir, pre_existing=pre_existing)
        raise
    except subprocess.CalledProcessError as exc2:
        stderr2 = exc2.stderr or ""
        # Worktree dir is already registered in git — treat as resumed
        if "already checked out" in stderr2 and workspace_dir.exists():
            logger.info(
                "Worktree for branch=%s already registered at %s — resuming",
                branch,
                workspace_dir,
            )
        else:
            logger.error("git worktree add failed for branch=%s: %s", branch, stderr2)
            raise


def _enforce_limit(agent_id: str, max_per_agent: int, root: Path) -> None:
    """Evict oldest worktree(s) for agent_id if the per-agent limit would be exceeded.

    All worktrees count toward the limit, but only unlocked ones are eviction
    candidates.  Worktrees with an active-lock file are in use by a running
    subprocess and must never be evicted (GH#6471 follow-up: MVA-1154).
    """
    workspace_base = root / _WORKSPACE_BASE_NAME
    total_count = 0
    eviction_candidates: list[tuple[float, str]] = []

    for entry in workspace_base.iterdir():
        if not entry.is_dir() or not entry.name.startswith("task-"):
            continue
        meta_file = entry / _META_FILENAME
        if not meta_file.exists():
            continue
        try:
            with meta_file.open() as fh:
                meta = json.load(fh)
            if meta.get("agent_id") != agent_id:
                continue
            total_count += 1
            if (entry / _ACTIVE_LOCK_FILENAME).exists():
                continue  # count but do not add to eviction candidates
            ts = datetime.fromisoformat(meta["created_at"]).timestamp()
            task_id = entry.name[len("task-") :]
            eviction_candidates.append((ts, task_id))
        except (json.JSONDecodeError, KeyError, ValueError):
            pass

    overage = total_count - max_per_agent + 1
    if overage <= 0:
        return

    eviction_candidates.sort()  # oldest first
    for _, oldest_task_id in eviction_candidates[:overage]:
        entry = workspace_base / f"task-{oldest_task_id}"
        try:
            # Guard the check-and-evict against a concurrent resume of this
            # worktree (GH#11059): a resume between candidate-selection and here
            # holds the guard / re-adds .active-lock → skip it.
            with _worktree_guard(entry, blocking=False) as guarded:
                if not guarded or (entry / _ACTIVE_LOCK_FILENAME).exists():
                    logger.debug("Skipping now-active workspace task=%s during limit eviction", oldest_task_id)
                    continue
                logger.info(
                    "Evicting oldest workspace task=%s for agent=%s (limit=%d)",
                    oldest_task_id,
                    agent_id,
                    max_per_agent,
                )
                release_workspace(oldest_task_id, root, force_branch=False)
        except Exception as exc:
            logger.warning("Eviction failed for task=%s: %s", oldest_task_id, exc)
