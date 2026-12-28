# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""One copy at a time into a deployed directory (#23746).

A deploy or restore ``rsync`` that outlasts its caller's wait is left running, because one that is killed
halfway leaves files of two versions (#23741). Until it ends, this module knows about it:

* a second sync into the directory is refused, and so is a snapshot of it;
* a restore waits for it, and so does a restart of a service that runs from it;
* our own restart waits for every copy, since systemd stops them together with this process.

A wait has a limit. A copy still running then is stopped, and the step log says that the directory is not complete.
The record is this process's own: a copy that a playbook makes is not in it.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
from typing import Awaitable, Callable, Dict, Iterable, List, Sequence, Tuple

from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.subprocess_reap import GRACE_SECONDS, kill_and_reap
from services.deployed_dir_resolver import get_release_component_dir

logger = get_logger(__name__)

#: Seconds a restore or a restart waits for a copy that is still writing, before it stops that copy.
COPY_WAIT_S = env_int_clamped("AUTOBOT_SYNC_COPY_WAIT_S", 900, min_v=1)

#: Seconds without any data after which a copy from another machine ends by itself.
COPY_STALL_S = env_int_clamped("AUTOBOT_SYNC_COPY_STALL_S", 120, min_v=1)

#: The step-log words for the state a copy leaves its directory in.
COPIED_COMPLETELY = "sync: files copied completely"
NOT_COMPLETE = "the directory may hold files of two versions"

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


async def communicate_or_leave_running(
    proc: asyncio.subprocess.Process, what: str, *, timeout: float, on_end: Callable[[], None] | None = None
) -> bytes:
    """The output of *proc*; on a timeout the error propagates and *proc* runs on to its end (#23741).

    For an rsync that writes a live component tree: killed halfway it leaves files of two versions, left
    running it completes. Its output is still read after the timeout, because a full pipe would stall it.
    *on_end* is called when it has ended, in time or late.
    """
    late, ended = False, None

    def finished(task: asyncio.Future) -> None:
        nonlocal ended
        _READING.discard(task)
        ended = task
        if on_end is not None:
            on_end()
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


class CopyInProgress(RuntimeError):
    """Another copy is still writing the directory."""


class _Copy:
    """One running copy: what it is, its process once started, and whether it has ended."""

    def __init__(self, what: str) -> None:
        self.what = what
        self.proc: asyncio.subprocess.Process | None = None
        self.ended = asyncio.Event()


#: The running copies, by the real path of the directory they write.
_COPIES: Dict[str, _Copy] = {}


def remote_copy_args(ssh_key: str) -> List[str]:
    """The rsync arguments for a source on another machine: the ssh command, and an end for a stalled transfer.

    rsync's own limit covers a transfer in which nothing arrives any more, ssh's a connection that is never made.
    """
    ssh = f"ssh -i {ssh_key} -o StrictHostKeyChecking=accept-new -o ConnectTimeout={COPY_STALL_S}"
    return [f"--timeout={COPY_STALL_S}", "-e", ssh]


def _key(tree: object) -> str:
    return os.path.realpath(str(tree))


def _end(tree: str, copy: _Copy) -> None:
    if _COPIES.get(tree) is copy:
        del _COPIES[tree]
    copy.ended.set()


def copy_in_progress(tree: object) -> str | None:
    """Why nothing else may write or snapshot *tree* now, or None."""
    copy = _COPIES.get(_key(tree))
    return None if copy is None else f"{copy.what} is still writing this directory; try again when it has ended"


async def copy_tree(cmd: Sequence[str], tree: object, what: str, *, timeout: float) -> Tuple[int | None, bytes]:
    """Run the rsync *cmd*, which writes *tree*; its return code and output.

    Raises ``CopyInProgress`` when another copy is writing *tree*, and ``TimeoutError`` when *cmd* outlasts
    *timeout*: it then runs on, and *tree* stays taken until it ends.
    """
    if why := copy_in_progress(tree):
        raise CopyInProgress(f"not started: {why}")
    key, copy = _key(tree), _Copy(what)
    _COPIES[key] = copy
    try:
        copy.proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
        )
    except BaseException:
        _end(key, copy)
        raise
    output = await communicate_or_leave_running(copy.proc, what, timeout=timeout, on_end=lambda: _end(key, copy))
    return copy.proc.returncode, output


async def _stop(tree: str, copy: _Copy) -> None:
    """Stop *copy*, which outlasted every limit, and free its directory."""
    if copy.proc is not None:
        await kill_and_reap(copy.proc, terminate_first=True)
    with contextlib.suppress(asyncio.TimeoutError):
        await asyncio.wait_for(copy.ended.wait(), timeout=GRACE_SECONDS)
    _end(tree, copy)


async def end_running_copies(trees: Iterable[object] | None, steps: List[str]) -> None:
    """Return when no copy writes any of *trees* (None: any directory), and note in *steps* how each one ended."""
    wanted = None if trees is None else {_key(tree) for tree in trees}
    while running := [item for item in _COPIES.items() if wanted is None or item[0] in wanted]:
        tree, copy = running[0]
        steps.append(f"waiting for {copy.what}, which is still copying")
        try:
            await asyncio.wait_for(copy.ended.wait(), timeout=COPY_WAIT_S)
        except asyncio.TimeoutError:
            await _stop(tree, copy)
            logger.error("%s did not end within %ss and was stopped", copy.what, COPY_WAIT_S)
            steps.append(f"{copy.what}: stopped after {COPY_WAIT_S}s; {NOT_COMPLETE}")
            continue
        returncode = copy.proc.returncode if copy.proc is not None else None
        done = "ended; files copied completely" if returncode == 0 else f"failed (rc={returncode}); {NOT_COMPLETE}"
        steps.append(f"{copy.what}: {done}")


async def end_copies_before_restart(component: str | None, restarts_us: bool, steps: List[str]) -> None:
    """Wait for the copies a restart of *component*'s services must not meet (#23746).

    A service runs from its component's directory and the shared library. Restarting ourselves (*restarts_us*)
    would stop every copy, whatever it writes.
    """
    if not _COPIES:
        return
    trees = None if restarts_us or component is None else map(get_release_component_dir, (component, "autobot_shared"))
    await end_running_copies(trees, steps)
