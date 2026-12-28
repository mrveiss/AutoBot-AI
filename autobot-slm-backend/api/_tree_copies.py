# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""One use at a time of a deployed directory: a copy into it, a snapshot of it, a restart from it (#23746).

A deploy or restore ``rsync`` that outlasts its caller's wait is left running, because one that is killed
halfway leaves files of two versions (#23741). Until it ends, this module knows about it:

* a second sync into the directory is refused, and so is a snapshot of it;
* a restore waits for it, and so does a restart of a service that runs from it;
* our own restart waits for every copy, since systemd stops them together with this process;
* a start or restart of such a service that a person or the reconciler asks for is refused.

A snapshot and a restart take the directory in the same way, so no copy starts while they run.

A wait has a limit. A copy still running then is stopped, and the step log says that the directory is not complete.
The record is this process's own: a copy that a playbook makes is not in it.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
from typing import AsyncIterator, Awaitable, Callable, Dict, Iterable, List, Mapping, Sequence, Tuple

from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.network_utils import is_local_ip
from autobot_shared.subprocess_reap import GRACE_SECONDS, communicate_or_kill, kill_and_reap
from services.deployed_dir_resolver import get_release_component_dir
from services.service_restart import ServiceActionRefused, check_service_actions_with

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
        stdout, _ = await asyncio.wait_for(_shielded(_to_the_end(proc), finished), timeout=timeout)
        return stdout or b""
    except (asyncio.TimeoutError, asyncio.CancelledError):
        late = True
        if ended is not None:  # it finished in the same step in which the wait gave up
            _log_late_end(ended, what, proc.returncode)
        raise


class CopyInProgress(RuntimeError):
    """Something else is still using the directory."""


class _Use:
    """One use of a directory: what it is, whether it writes, its process if it has one, whether it has ended."""

    def __init__(self, what: str, writes: bool = False) -> None:
        self.what = what
        self.writes = writes
        self.proc: asyncio.subprocess.Process | None = None
        self.ended = asyncio.Event()


#: What uses which directory now, by its real path: a copy into it, a snapshot of it, a restart of its services.
_IN_USE: Dict[str, _Use] = {}

#: The key of a use that covers every directory.
_EVERY_TREE = "*"


def remote_copy_args(ssh_key: str) -> List[str]:
    """The rsync arguments for a source on another machine: the ssh command, and an end for a stalled transfer.

    rsync's own limit covers a transfer in which nothing arrives any more, ssh's a connection that is never made.
    """
    ssh = f"ssh -i {ssh_key} -o StrictHostKeyChecking=accept-new -o ConnectTimeout={COPY_STALL_S}"
    return [f"--timeout={COPY_STALL_S}", "-e", ssh]


def _key(tree: object) -> str:
    return os.path.realpath(str(tree))


def _end(tree: str, use: _Use) -> None:
    if _IN_USE.get(tree) is use:
        del _IN_USE[tree]
    use.ended.set()


def _user_of(tree: object) -> str | None:
    """What uses *tree* now, or None."""
    use = _IN_USE.get(_key(tree)) or _IN_USE.get(_EVERY_TREE)
    return None if use is None else use.what


def copy_in_progress(tree: object) -> str | None:
    """Why nothing else may write or read *tree* now, or None."""
    what = _user_of(tree)
    return None if what is None else f"{what} is still using this directory; try again when it has ended"


async def _to_the_end(proc: asyncio.subprocess.Process) -> Tuple[bytes, bytes]:
    """The output of *proc*; returns or raises only after it has ended, also when its output cannot be read."""
    try:
        return await proc.communicate()
    except Exception:
        await proc.wait()
        raise


async def copy_tree(
    cmd: Sequence[str], tree: object, what: str, *, timeout: float, runs_on: bool = True
) -> Tuple[int | None, bytes]:
    """Run the rsync *cmd*, which writes *tree* or reads it for a snapshot; its return code and output.

    Raises ``CopyInProgress`` when *tree* is in use, and ``TimeoutError`` when *cmd* outlasts *timeout*. It then
    runs on, and *tree* stays taken until it ends; with *runs_on* False it is stopped instead.
    """
    if why := copy_in_progress(tree):
        raise CopyInProgress(f"not started: {why}")
    key, use = _key(tree), _Use(what, writes=runs_on)
    _IN_USE[key] = use
    try:
        use.proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
        )
        if not runs_on:
            stdout, _ = await communicate_or_kill(use.proc, timeout=timeout)
            _end(key, use)
            return use.proc.returncode, stdout or b""
    except BaseException:
        _end(key, use)
        raise
    output = await communicate_or_leave_running(use.proc, what, timeout=timeout, on_end=lambda: _end(key, use))
    return use.proc.returncode, output


async def _stopped(use: _Use) -> bool:
    """Stop *use*, which outlasted every limit. False when it did not end: its directory then stays taken."""
    if use.proc is not None:
        await kill_and_reap(use.proc, terminate_first=True)
    with contextlib.suppress(asyncio.TimeoutError):
        await asyncio.wait_for(use.ended.wait(), timeout=GRACE_SECONDS)
    return use.ended.is_set()


def _how_it_ended(use: _Use) -> str:
    if not use.writes:
        return "ended"
    returncode = use.proc.returncode
    return "ended; files copied completely" if returncode == 0 else f"failed (rc={returncode}); {NOT_COMPLETE}"


async def end_running_copies(trees: Iterable[object] | None, steps: List[str]) -> None:
    """Return when nothing uses any of *trees* (None: any directory), and note in *steps* how each use ended.

    One that outlasts the wait and cannot be stopped is named in *steps* and keeps its directory.
    """
    wanted = None if trees is None else {_EVERY_TREE, *map(_key, trees)}
    stuck: List[_Use] = []
    while waiting_for := [
        use for tree, use in _IN_USE.items() if (wanted is None or tree in wanted) and use not in stuck
    ]:
        use = waiting_for[0]
        steps.append(f"waiting for {use.what}, which is still running")
        try:
            await asyncio.wait_for(use.ended.wait(), timeout=COPY_WAIT_S)
            steps.append(f"{use.what}: {_how_it_ended(use)}")
        except asyncio.TimeoutError:
            stopped = await _stopped(use)
            if not stopped:
                stuck.append(use)
            how = "stopped" if stopped else "could not be stopped"
            logger.error("%s did not end within %ss: %s", use.what, COPY_WAIT_S, how)
            steps.append(f"{use.what}: {how} after {COPY_WAIT_S}s" + (f"; {NOT_COMPLETE}" if use.writes else ""))


@contextlib.asynccontextmanager
async def restart_window(components: Iterable[str], restarts_us: bool, steps: List[str]) -> AsyncIterator[None]:
    """Wait for the copies a restart must not meet, and let no new one start while the block restarts (#23746).

    *components* are those whose services restart; each also runs from the shared library. Restarting ourselves
    (*restarts_us*) would stop every copy, whatever it writes.
    """
    trees = {_key(get_release_component_dir(component)) for component in {*components, "autobot_shared"}}
    await end_running_copies(None if restarts_us else trees, steps)
    use = _Use("a restart of its services")
    taken = [tree for tree in ({_EVERY_TREE} if restarts_us else trees) if tree not in _IN_USE]
    _IN_USE.update(dict.fromkeys(taken, use))  # no await since the wait ended, so nothing came between
    try:
        yield
    finally:
        for tree in taken:
            _end(tree, use)


def refuse_actions_during_copies(units_of: Mapping[str, Sequence[str]], own_unit: str) -> None:
    """From now on, refuse a service action on this machine that would meet a running copy (#23746).

    *units_of* names the units that run from each component. Stopping one is harmless to a copy, but anything that
    ends *own_unit*, the unit of this process, ends every copy. A copy that starts later is not held back: the
    deploy that makes it restarts the services itself.
    """

    def check(host: str | None, action: str, units: Sequence[str]) -> None:
        if not _IN_USE:
            return
        names = {unit.removesuffix(".service") for unit in units}
        ends_us = own_unit in names and action in ("stop", "restart")
        if not ends_us and action not in ("start", "restart"):
            return
        if host is not None and not is_local_ip(host):
            return
        trees = [get_release_component_dir(name) for name, its_units in units_of.items() if names & set(its_units)]
        in_use = [use.what for use in _IN_USE.values()] if ends_us else [w for t in trees if (w := _user_of(t))]
        if in_use:
            raise ServiceActionRefused(f"not done now: {in_use[0]} is still running; try again when it has ended")

    check_service_actions_with(check)
