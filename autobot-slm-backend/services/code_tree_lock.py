# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One lock for the ``code_source`` checkout, which every playbook run reads and some reset (#14570).

A run holds the lock shared for as long as it lives, and whoever changes the checkout holds it
exclusively, so no run sees its roles and templates change. The lock is a file beside the checkout
(``.code_source.lock``), not memory: a detached self-update outlives this service, and a playbook
started by hand (``scripts/sync_code_tree.sh``) takes the same one.

* :func:`tree_for_run` is for a run that wants current code. It syncs only while nobody uses the
  checkout. Otherwise the run goes ahead on the code that is there and says so.
* A run that must have a certain commit (a self-update, a rollback) waits for the others to end, for a
  limited time. While it waits, a second lock (``.code_source.update.lock``) holds new runs back.
* :func:`reader_argv` wraps a command that only reads the checkout.

The lock belongs to ansible itself (``flock --no-fork``), so it is free only when ansible has really ended,
also when ansible needs a moment to stop. Ansible starts ssh without passing descriptors on, so an ssh
connection that it leaves behind does not hold the lock.
"""

import asyncio
import fcntl
import json
import os
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import AsyncIterator, Awaitable, Callable, Dict, List

from autobot_shared.env_utils import env_int_clamped
from autobot_shared.git_probe import start_git
from autobot_shared.logging_manager import get_logger
from autobot_shared.subprocess_reap import communicate_or_kill

logger = get_logger(__name__)

#: Seconds a self-update or a rollback waits for the runs that use the checkout.
UPDATE_WAIT_S = env_int_clamped("SLM_CODE_TREE_UPDATE_WAIT_S", 900, 1, 7200)
#: Seconds an ordinary run waits for a sync, or for a waiting self-update, to be done with the checkout.
READER_WAIT_S = env_int_clamped("SLM_CODE_TREE_READER_WAIT_S", 180, 1, 3600)
#: The same for a run with a time limit of its own: an automatic restart, which is tried again soon anyway.
TIMED_RUN_WAIT_S = 10
#: The same for a code pull that a person asked for and whose answer they are waiting for.
REQUEST_WAIT_S = 10
_POLL_S = 0.5
#: Exit code of a :func:`reader_argv` command that did not get the lock, so the command never started.
#: ``ansible-playbook`` has no such code; ``scripts/sync_code_tree.sh`` uses the same one.
TREE_BUSY_EXIT = 75
TREE_BUSY_TEXT = "The playbook was not started: the code checkout stayed in use by another run. Try again later."
_GIT_TIMEOUT_S = 10

#: What each descriptor of this process is held for; other processes are looked up in ``/proc``.
_held: Dict[int, str] = {}

Sync = Callable[[], Awaitable[str | None]]


class CodeTreeBusy(RuntimeError):
    """The checkout stayed in use; the message names who uses it."""

    returncode = TREE_BUSY_EXIT

    def result(self, playbook_name: str) -> dict:
        """The failed result of a run of *playbook_name* that did not start."""
        message = f"{playbook_name} was not started: {self}."
        return {"success": False, "output": message, "returncode": self.returncode, "timed_out": False}


class CodeTreeUnlockable(CodeTreeBusy):
    """The lock file cannot be opened. No wait cures that, so it counts as a failure, not as busy."""

    returncode = -1


@dataclass
class TreeUse:
    """What a run knows about the code it runs on."""

    commit: str = ""
    #: The commit the fleet update deploys (its ``deploy_ref``, which need not be ``commit``); "" for other runs.
    deploy_commit: str = ""
    refreshed: bool = True
    #: Why the last sync of this checkout failed; None when it succeeded.
    failure: str | None = None
    #: Whether the checkout is under the lock, i.e. there is one to protect.
    locked: bool = False

    def notice(self) -> str | None:
        """One line for the person who started the run; None when it ran on freshly synced code."""
        if self.refreshed and not self.failure:
            return None
        commit = self.commit[:10] or "unknown"
        if self.failure:
            return f"[CODE] This run used commit {commit}. The last code sync failed: {self.failure}"
        return f"[CODE] This run used commit {commit}. Another run was using the code, so it was not synced first."


def playbook_vars(use: TreeUse) -> Dict[str, str]:
    """Extra vars that tell a playbook with a sync step of its own that the checkout is held, and synced or not."""
    return {"code_source_sync": "failed" if use.failure else "done"} if use.locked else {}


def sync_failure_result(playbook_name: str, strict: bool, sync_failure: str | None) -> dict | None:
    """What a failed code sync means for a run of *playbook_name*: a refusal when *strict*, else None.

    A self-update and the fleet update exist to deploy the newest code. Running them on the code that is
    there would be a silent stale deploy that reports success (#14524). Any other run goes on with it.
    """
    if sync_failure is None:
        return None
    if not strict:
        logger.warning(
            "code_source sync failed for %s -- running it on the code there is: %s", playbook_name, sync_failure
        )
        return None
    logger.error(
        "code_source sync failed before %s -- refusing a possibly stale deploy: %s", playbook_name, sync_failure
    )
    output = f"code_source sync failed before self-update of {playbook_name}: {sync_failure}"
    return {"success": False, "output": output, "returncode": -1, "timed_out": False}


def with_code_used(result: dict, use: TreeUse) -> dict:
    """*result*, saying which commit the run used and, first in its output, when that was not synced for it."""
    if not use.locked:
        return result
    if use.deploy_commit:
        result = {**result, "deployed_commit": use.deploy_commit}  # #24548: what the run's records name
    if result.get("returncode") == TREE_BUSY_EXIT:
        return {**result, "output": TREE_BUSY_TEXT}
    output = "\n".join(line for line in (use.notice(), result.get("output")) if line)
    return {**result, "output": output, "code_commit": use.commit, "code_refreshed": use.notice() is None}


def tree_root(ansible_dir: Path) -> Path | None:
    """The git checkout that holds *ansible_dir*; None when it is a deployed copy without git."""
    root = Path(ansible_dir).parent.parent
    return root if (root / ".git").exists() else None


def lock_path(root: Path) -> Path:
    """The lock file of the checkout at *root*: beside it, where no reset or rsync of it can remove the file."""
    return root.parent / f".{root.name}.lock"


def _gate_path(root: Path) -> Path:
    return root.parent / f".{root.name}.update.lock"


def _state_path(root: Path) -> Path:
    return root.parent / f".{root.name}.sync.json"


def reader_argv(ansible_dir: Path, cmd: List[str]) -> List[str]:
    """*cmd*, holding the checkout's shared lock for as long as it runs; unchanged without a checkout.

    ``flock`` becomes *cmd*, which then holds the lock itself, and so do the workers it forks. Whoever stops the
    run must stop its whole process group. ``sudo`` closes every descriptor it is given, so in front of it
    ``flock`` stays, and waits for it.
    """
    root = tree_root(ansible_dir)
    if root is None:
        return cmd
    wait = ["--wait", str(READER_WAIT_S), "--conflict-exit-code", str(TREE_BUSY_EXIT)]
    keep = "--close" if cmd[0] == "sudo" else "--no-fork"
    return ["flock", "--shared", keep, *wait, str(lock_path(root)), *cmd]


@asynccontextmanager
async def _descriptor(path: Path) -> AsyncIterator[int]:
    """An open lock file; closing it releases whatever lock it holds."""
    # Read-only is enough for flock, and works on a file that a playbook run by root created.
    try:
        fd = os.open(path, os.O_RDONLY | os.O_CREAT | os.O_CLOEXEC, 0o664)
    except OSError as exc:
        raise CodeTreeUnlockable(f"the lock file of the code checkout cannot be opened: {exc.strerror}") from exc
    try:
        yield fd
    finally:
        _held.pop(fd, None)
        os.close(fd)


def _try(fd: int, mode: int, purpose: str) -> bool:
    try:
        fcntl.flock(fd, mode | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    _held[fd] = purpose
    return True


async def _take(fd: int, mode: int, purpose: str, deadline: float, path: Path) -> None:
    """Lock *fd*, polling so that the event loop stays free; :class:`CodeTreeBusy` at *deadline*."""
    while not _try(fd, mode, purpose):
        if time.monotonic() >= deadline:
            users = ", ".join(holders(path)) or "another process"
            raise CodeTreeBusy(f"the code checkout is in use by {users}; try again when that has ended")
        await asyncio.sleep(_POLL_S)


def _purpose_of(pid: int) -> str:
    """The playbook in a process's command line, else its id."""
    try:
        argv = Path(f"/proc/{pid}/cmdline").read_bytes().decode("utf-8", errors="replace").split("\0")
    except OSError:
        return f"process {pid}"
    playbooks = [Path(arg).name for arg in argv if arg.endswith((".yml", ".yaml")) and "inventory" not in arg]
    return f"{playbooks[0]} (process {pid})" if playbooks else f"process {pid}"


def holders(path: Path) -> List[str]:
    """Who holds the lock file at *path*: runs of this process by name, others by their playbook."""
    try:
        inode = os.stat(path).st_ino
        locks = Path("/proc/locks").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    # "1: FLOCK  ADVISORY  READ 1234 08:01:5678 0 EOF"; a waiter has "->" after the number.
    fields = [line.split() for line in locks if "->" not in line]
    # A run started by this service has two holders: this process and the ``flock`` around ansible.
    pids = {int(f[4]) for f in fields if len(f) > 5 and f[1] == "FLOCK" and f[5].rsplit(":", 1)[-1] == str(inode)}
    own = [purpose for fd, purpose in _held.items() if _same_file(fd, inode)] if os.getpid() in pids else []
    others = [_purpose_of(pid) for pid in sorted(pids) if pid not in (os.getpid(), 0, -1)]
    return sorted(own) + [name for name in others if name.split(" (")[0] not in own]


def _same_file(fd: int, inode: int) -> bool:
    try:
        return os.fstat(fd).st_ino == inode
    except OSError:
        return False


async def _git_line(root: Path, *args: str) -> str:
    """What git prints for *args* in *root*; empty when git cannot say."""
    try:
        proc = await start_git("-C", str(root), *args)
        stdout, _ = await communicate_or_kill(proc, timeout=_GIT_TIMEOUT_S, process_group=True)
    except (OSError, asyncio.TimeoutError) as exc:
        logger.warning("Could not read the commit of %s: %s", root, exc)
        return ""
    return stdout.decode("utf-8", errors="replace").strip() if proc.returncode == 0 else ""


async def head_commit(root: Path) -> str:
    """The commit checked out at *root*; empty when git cannot say."""
    return await _git_line(root, "rev-parse", "HEAD")


async def ref_commit(root: Path, ref: str) -> str:
    """The commit a playbook deploys for *ref*, by the rule of ``point_ref_at_origin`` in ``sync_code_tree.sh``.

    A branch that is not the one checked out is brought to what was fetched before the playbook reads it.
    """
    if await _git_line(root, "branch", "--show-current") != ref:
        fetched = await _git_line(root, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{ref}^{{commit}}")
        if fetched:
            return fetched
    return await _git_line(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")


async def _note_deploy_commit(root: Path, use: TreeUse, purpose: str, commit: str | None) -> None:
    """For the fleet update, read once, while the checkout is held, the commit the run deploys (#24548)."""
    from services.rollback_target import DEFAULT_DEPLOY_REF, FLEET_UPDATE_PLAYBOOK  # noqa: PLC0415

    if purpose == FLEET_UPDATE_PLAYBOOK:
        use.deploy_commit = await ref_commit(root, commit or DEFAULT_DEPLOY_REF)


def record_sync(root: Path, failure: str | None) -> None:
    """Keep the outcome of a sync with the checkout, for the runs that use it without syncing."""
    if not (root / ".git").exists():
        return
    path = _state_path(root)
    staged = path.with_name(f"{path.name}.{os.getpid()}")
    staged.write_text(json.dumps({"failure": failure}), encoding="utf-8")
    os.replace(staged, path)


def last_failure(root: Path) -> str | None:
    """Why the checkout's last sync failed; None when it succeeded or none was recorded."""
    try:
        failure = json.loads(_state_path(root).read_text(encoding="utf-8"))["failure"]
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return f"its result cannot be read ({type(exc).__name__})"
    return str(failure) if failure else None


async def _sync_and_share(root: Path, fd: int, purpose: str, sync: Sync) -> TreeUse:
    """Sync under the exclusive lock on *fd*, then keep it shared for the run."""
    # A sync that is cut short must not leave an earlier success on record.
    record_sync(root, "it was interrupted")
    failure = await sync()
    record_sync(root, failure)
    # Changing the mode can let another sync in between, so the commit is read afterwards.
    await _take(fd, fcntl.LOCK_SH, purpose, time.monotonic() + READER_WAIT_S, lock_path(root))
    return TreeUse(commit=await head_commit(root), failure=failure, locked=True)


async def _use_when_free(root: Path, fd: int, purpose: str, sync: Sync, wait_s: float) -> TreeUse:
    """An ordinary run: sync if nobody uses the checkout, else share it as it is."""
    deadline = time.monotonic() + wait_s
    async with _descriptor(_gate_path(root)) as gate:
        await _take(gate, fcntl.LOCK_SH, purpose, deadline, _gate_path(root))
        if _try(fd, fcntl.LOCK_EX, purpose):
            return await _sync_and_share(root, fd, purpose, sync)
        await _take(fd, fcntl.LOCK_SH, purpose, deadline, lock_path(root))
    return TreeUse(commit=await head_commit(root), refreshed=False, failure=last_failure(root), locked=True)


async def _use_when_synced(root: Path, fd: int, purpose: str, sync: Sync, commit: str | None) -> TreeUse:
    """A run that must have *commit*, or the newest one: hold new runs back and wait for the current ones."""
    deadline = time.monotonic() + UPDATE_WAIT_S
    async with _descriptor(_gate_path(root)) as gate:
        await _take(gate, fcntl.LOCK_EX, purpose, deadline, _gate_path(root))
        if commit and _try(fd, fcntl.LOCK_SH, purpose):
            if (
                await head_commit(root) == commit and last_failure(root) is None
            ):  # another run of the same rollback put it there
                return TreeUse(commit=commit, locked=True)
            fcntl.flock(fd, fcntl.LOCK_UN)
        await _take(fd, fcntl.LOCK_EX, purpose, deadline, lock_path(root))
        return await _sync_and_share(root, fd, purpose, sync)


@asynccontextmanager
async def tree_for_run(
    ansible_dir: Path,
    purpose: str,
    sync: Sync,
    *,
    must_sync: bool = False,
    commit: str | None = None,
    timed: bool = False,
) -> AsyncIterator[TreeUse]:
    """Hold the checkout of *ansible_dir* for a run named *purpose*, synced by *sync* when possible.

    Args:
        sync: Brings the checkout up to date; returns why it could not, or None.
        must_sync: The run may not use the code as it is; wait for the other runs instead.
        commit: The one commit that satisfies ``must_sync``, when the run needs a certain one.
        timed: The run has a time limit, so it does not wait long for the checkout either.

    Raises:
        CodeTreeBusy: The checkout stayed in use for the whole wait.
    """
    root = tree_root(ansible_dir)
    if root is None:
        yield TreeUse(failure=await sync())
        return
    async with _descriptor(lock_path(root)) as fd:
        if must_sync:
            use = await _use_when_synced(root, fd, purpose, sync, commit)
        else:
            wait_s = min(TIMED_RUN_WAIT_S, READER_WAIT_S) if timed else READER_WAIT_S
            use = await _use_when_free(root, fd, purpose, sync, wait_s)
        await _note_deploy_commit(root, use, purpose, commit)
        yield use


@asynccontextmanager
async def tree_for_writing(root: Path | None, purpose: str, *, wait_s: float | None = None) -> AsyncIterator[None]:
    """Hold the checkout at *root* exclusively, to change it outside a playbook run.

    Waits as an update does unless *wait_s* says otherwise, and holds new runs back meanwhile: the code pull is
    the first step of an update.
    """
    if root is None or not (root / ".git").exists():
        yield
        return
    deadline = time.monotonic() + (UPDATE_WAIT_S if wait_s is None else wait_s)
    async with _descriptor(lock_path(root)) as fd:
        async with _descriptor(_gate_path(root)) as gate:
            await _take(gate, fcntl.LOCK_EX, purpose, deadline, _gate_path(root))
            await _take(fd, fcntl.LOCK_EX, purpose, deadline, lock_path(root))
        yield
