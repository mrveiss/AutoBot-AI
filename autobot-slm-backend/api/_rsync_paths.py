# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Path and rsync-argument helpers for component sync (#18052 extraction).

Lifted verbatim from ``api/code_sync.py``, which carried 168 top-level
definitions in 6,025 lines and sat exactly at its frozen size ceiling, so no
call site could be added to it without making room first.

These six were chosen because the dependency graph says they are separable, not
because their names grouped well. The obvious candidate -- the fleet/node
subsystem, 36 definitions and 1,122 lines -- is entangled: it calls 21 symbols
from the rest of the module and 17 of its own are called from outside, so
extracting it would mean circular imports or dragging half the file along.
These six call nothing in ``code_sync`` and read no module state beyond
``logger`` and two constants, which move with them.

They live in ``api/`` rather than ``services/`` deliberately. ``conftest.py``
AST-derives every ``services.*`` module ``code_sync`` imports and replaces it
with a MagicMock, so a pure helper moved to ``services/`` comes back as a mock
and every test exercising it through ``code_sync`` fails. The repo already
learned this: #16640 put role procedures in ``api/_colocated_role_procedures.py``
and #16310 put the full-tree surface in ``api/full_tree_drift.py``.

``code_sync`` re-exports them, so callers and tests reaching for
``api.code_sync._rsync_exclude_args`` keep working unchanged.
"""

from __future__ import annotations

import asyncio
import getpass
import shutil
from pathlib import Path
from typing import Awaitable, Callable, List

from autobot_shared.logging_manager import get_logger
from autobot_shared.subprocess_reap import communicate_or_kill
from services.deploy_artifacts import RSYNC_NEVER_WORLD_WRITABLE, rsync_artifact_excludes, rsync_host_state_args
from services.deployed_dir_resolver import get_release_component_dir
from services.drift_checker import deploy_only_entries, owned_subtrees

logger = get_logger(__name__)

#: How many blocked deletions to name in a preview before truncating.
_BLOCKED_DELETION_PREVIEW: int = 20

#: rsync's itemised marker for a deletion in `--delete` dry-run output.
_RSYNC_DELETE_MARKER: str = "*deleting"

#: Seconds to wait for `chown -R` over a built dist tree. Both of these were
#: bare literals inside `code_sync`, where the hardcoded-value baseline already
#: covered them by path; moving the code un-baselines them, which is the guard
#: working -- the numbers are now named where a reader meets them.
_CHOWN_TIMEOUT_S: float = 30.0

#: Seconds to wait for a snapshot restore rsync. Longer than the chown because
#: it copies a whole component tree rather than adjusting metadata.
_SNAPSHOT_RESTORE_TIMEOUT_S: float = 120.0

#: Reads that outlive their caller. The event loop keeps only a weak reference to a task.
_READING: set = set()

#: How many of the last bytes of a late child's output to log when it failed.
_LATE_OUTPUT_TAIL: int = 500


def _shielded(output: Awaitable, finished: Callable[[asyncio.Future], None]) -> asyncio.Future:
    """Read *output* in a task of its own, which a cancelled wait does not stop, and call *finished* after it."""
    task = asyncio.ensure_future(output)
    _READING.add(task)
    task.add_done_callback(finished)
    return asyncio.shield(task)


def _log_late_end(task: asyncio.Future, what: str, returncode: int | None) -> None:
    """Record how a child ended after its caller gave up on it: nothing else reports that."""
    if task.cancelled():
        return
    if error := task.exception():
        logger.error("%s: its output was lost after its caller stopped waiting: %s", what, error)
    elif returncode:
        tail = (task.result()[0] or b"")[-_LATE_OUTPUT_TAIL:].decode(errors="replace")
        logger.error("%s failed after its caller stopped waiting: rc=%s: %s", what, returncode, tail)
    else:
        logger.warning("%s completed after its caller stopped waiting", what)


async def communicate_or_leave_running(proc: asyncio.subprocess.Process, what: str, *, timeout: float) -> bytes:
    """The output of *proc*; on a timeout the error propagates and *proc* runs on to its end (#23741).

    For an rsync that writes a live component tree: killed halfway it leaves files of two versions, left
    running it completes. Its output is still read after the timeout, because a full pipe would stall it.
    A restart of this service ends it early, and nothing yet refuses a second copy meanwhile: #23746.
    """
    late, ended = False, None

    def finished(task: asyncio.Future) -> None:
        nonlocal ended
        _READING.discard(task)
        ended = task
        if late:
            _log_late_end(task, what, proc.returncode)

    try:
        stdout, _ = await asyncio.wait_for(_shielded(proc.communicate(), finished), timeout=timeout)
        return stdout or b""
    except (asyncio.TimeoutError, asyncio.CancelledError):
        late = True
        if ended is not None:  # it finished in the same step in which the wait gave up
            _log_late_end(ended, what, proc.returncode)
        raise


def _with_blocked_paths(message: str, blocked: List[str]) -> str:
    """Append the would-be-deleted paths to a refusal message (#13851).

    The async job row carries only a message, so the paths at stake must travel
    inside it or the operator polling job status is told a resolve refused
    without being told what it was protecting.
    """
    if not blocked:
        return message
    shown = blocked[:_BLOCKED_DELETION_PREVIEW]
    suffix = f" (+{len(blocked) - len(shown)} more)" if len(blocked) > len(shown) else ""
    return f"{message} Paths: {', '.join(shown)}{suffix}"


def _rsync_exclude_args(excludes: List[str], component: str | None = None) -> List[str]:
    """Build --exclude args from caller excludes, canonical build/deploy
    artifacts, protected runtime paths, and other components' subtrees.

    Canonical artifact excludes (#11459) are injected here — the single rsync
    chokepoint — so every sync ignores exactly what the drift checker skips
    (shared source: services/deploy_artifacts.py). This keeps rsync and drift in
    lockstep: previously ``*.egg-info`` etc. were drift-skipped (#11440) but
    still deleted-and-resynced, churning the deployed tree. Protected paths
    (#9970) must survive every delete-style sync.

    #13851: when *component* is given, subtrees owned by ANOTHER component and
    the component's deploy-only entries are excluded too, anchored at the
    transfer root so a same-named directory deeper in the tree is unaffected.
    Defence in depth: the backend's delete-style resolve would have removed 34
    files under ``autobot-backend/plugins`` — perfectly in sync with their
    real source (the ``plugins`` component), invisible to a walk that only
    knows about ``code_source/autobot-backend``.

    Subtrees get a trailing slash (they are directories); deploy-only entries do
    not, because the set holds files (``config/npu_workers.yaml``), symlinks
    (``autobot_shared``) and rendered artifacts (``npu-worker.py``) alike, and
    an anchored pattern without a trailing slash matches all three.
    """
    foreign: List[str] = []
    if component is not None:
        foreign = [f"/{sub}/" for sub in sorted(owned_subtrees(component))]
        foreign += [f"/{path}" for path in sorted(deploy_only_entries(component))]
    merged = list(dict.fromkeys([*excludes, *rsync_artifact_excludes(), *foreign]))
    # Host-state args go FIRST: they carry `--include` entries, and rsync applies
    # the first matching rule (#14231). Dedup spans the whole list, not just
    # `merged` -- a caller passing `.env` would otherwise emit it twice.
    return list(dict.fromkeys([*rsync_host_state_args(), *(f"--exclude={exc}" for exc in merged)]))


def _parse_rsync_deletions(output: str) -> List[str]:
    """Extract the paths a `--dry-run --delete` rsync reported it would remove.

    rsync prints ``*deleting`` followed by column padding and the path. Only the
    leading padding is stripped: a trailing space is a legal filename character
    and removing it would misreport the path. Note that a removed directory is
    itemized once per level, so the list can be longer than the file count —
    which is the safe direction for a guard.
    """
    deletions: List[str] = []
    for line in output.splitlines():
        if line.startswith(_RSYNC_DELETE_MARKER):
            path = line[len(_RSYNC_DELETE_MARKER) :].lstrip(" ")
            if path:
                deletions.append(path)
    return deletions


async def _chown_dist(dist_dir: Path, owner_spec: str) -> int:
    """``sudo chown -R`` *dist_dir* to *owner_spec* and return the exit code."""
    proc = await asyncio.create_subprocess_exec(
        "sudo",
        "chown",
        "-R",
        owner_spec,
        str(dist_dir),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    await communicate_or_kill(proc, timeout=_CHOWN_TIMEOUT_S)
    return proc.returncode


async def _ensure_dist_writable(frontend_dir: str, steps: List[str]) -> None:
    """Chown the legacy dist/ to the running service user (#11364, #15648).

    The build writes ``dist-<id>/`` (#15889); what still touches dist/ is the publish's removal
    of the pre-#15610 directory, which root-owned files from a prior Ansible build make fail
    with EACCES. Service user = getpass.getuser(). Failure is non-fatal -- step recorded.
    """
    dist_dir = Path(frontend_dir) / "dist"
    if not dist_dir.exists():
        steps.append("dist: no dist/ directory — ownership check skipped")
        return
    service_user = getpass.getuser()
    owner_spec = f"{service_user}:{service_user}"
    try:
        rc = await _chown_dist(dist_dir, owner_spec)
        if rc == 0:
            logger.info("dist: chown -R %s %s ok", owner_spec, dist_dir)
            steps.append("dist: normalized ownership")
        else:
            logger.warning("dist: chown -R %s %s rc=%d", owner_spec, dist_dir, rc)
            steps.append(f"dist: chown failed (rc={rc}) — attempting build anyway")
    except Exception as exc:
        logger.warning("dist: chown error for %s: %s", dist_dir, exc)
        steps.append(f"dist: chown error: {exc} — attempting build anyway")


def _prune_old_snapshots(snap_base: Path, component: str, max_keep: int) -> None:
    """Remove oldest snapshot dirs for *component* beyond *max_keep* (#11404)."""
    prefix = f"{component}_"
    dirs = sorted(
        (d for d in snap_base.iterdir() if d.is_dir() and d.name.startswith(prefix)),
        key=lambda d: d.stat().st_mtime,
    )
    for old in dirs[:-max_keep] if max_keep > 0 else dirs:
        try:
            shutil.rmtree(old, ignore_errors=True)
            logger.info("snapshot prune: removed %s", old)
        except OSError as exc:
            logger.warning("snapshot prune: failed to remove %s: %s", old, exc)


def _discard_partial(path: Path) -> None:
    """Remove the unfinished file or directory *path*; one that cannot be removed is logged, not raised (#23741)."""
    try:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("unfinished %s could not be removed: %s", path, exc)


def _discard_snapshot(snap_base: Path, name: str) -> None:
    """Remove the unfinished snapshot *name*, so that pruning never keeps it over a complete one (#23741)."""
    try:
        for entry in snap_base.iterdir():
            if entry.name == name:
                _discard_partial(entry)
    except OSError as exc:
        logger.warning("snapshot: unfinished %s could not be looked up: %s", name, exc)


async def _restore_component_snapshot(component: str, snapshot: str, steps: List[str]) -> bool:
    """Rsync *snapshot* back over the deployed dir for *component* (#11404).

    Split out of _rollback_component (#15323) so the caller can restart
    UNCONDITIONALLY afterwards — this only reports whether the revert itself
    landed, it never decides whether to restart.

    Returns True on a clean rsync (rc=0); False on a failed/timed-out/errored
    restore, each case logged and recorded in *steps*.
    """
    deployed_dir = get_release_component_dir(component)
    steps.append(f"rollback: restoring {component} from {snapshot}")
    try:
        proc = await asyncio.create_subprocess_exec(
            "rsync",
            "-a",
            RSYNC_NEVER_WORLD_WRITABLE,
            "--delete",
            f"{snapshot}/",
            f"{deployed_dir}/",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        stdout = await communicate_or_leave_running(
            proc, f"rollback: rsync restore of {component}", timeout=_SNAPSHOT_RESTORE_TIMEOUT_S
        )
        out = stdout.decode(errors="replace")
        if proc.returncode == 0:
            steps.append(f"rollback: restored from {snapshot}")
            logger.info("rollback: %s restored from %s", component, snapshot)
            return True
        steps.append(f"rollback: rsync restore failed (rc={proc.returncode}): {out[:200]}")
        logger.error("rollback: rsync restore failed for %s: %s", component, out[-300:])
        return False
    except asyncio.TimeoutError:
        steps.append(f"rollback: rsync restore timed out after {_SNAPSHOT_RESTORE_TIMEOUT_S:g}s; still running")
        logger.error("rollback: rsync restore timed out for %s", component)
        return False
    except Exception as exc:
        steps.append(f"rollback: rsync restore error: {exc}")
        logger.error("rollback: rsync restore error for %s: %s", component, exc)
        return False
