# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""One use at a time of a deployed directory: a copy into it, a snapshot of it, a restart from it (#23746).

A deploy or restore ``rsync`` that outlasts its caller's wait is left running, because one that is killed
halfway leaves files of two versions (#23741). Until it ends, this module knows about it:

* a second sync into the directory is refused, and so is a snapshot of it;
* a restore waits for it, and so does a restart of a service that runs from it;
* our own restart waits for every copy, since systemd stops them together with this process;
* a start or restart of such a service that a person or the reconciler asks for is refused.

A copy waits for a restart that already runs, and is refused while another copy or a snapshot runs.

A snapshot and a restart are uses of the directory as well: no copy runs beside one of them. They do not
disturb each other, and neither do restarts of different services. A second one of the same service is refused.

A wait has a limit. A copy still running then is stopped, and the step log says that the directory is not complete.
The record is this process's own: a copy that a playbook makes is not in it.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import os
from typing import (
    AbstractSet,
    AsyncIterator,
    Awaitable,
    Callable,
    Dict,
    FrozenSet,
    Iterable,
    Iterator,
    List,
    Mapping,
    Sequence,
    Tuple,
)

from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.network_utils import get_local_ips, is_local_ip
from autobot_shared.subprocess_reap import GRACE_SECONDS, communicate_or_kill, kill_and_reap, note_killed
from services.deployed_dir_resolver import get_release_component_dir
from services.service_restart import ServiceActionRefused, guard_service_actions_with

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
    """One use of some directories: what it is, whether it writes or only reads them, whether it has ended.

    *trees* are real paths, or ``_EVERY_TREE``. *restarts* names the units that a restart is about.
    """

    def __init__(
        self,
        what: str,
        trees: Iterable[str],
        writes: bool = False,
        only_reads: bool = False,
        restarts: Iterable[str] = (),
    ) -> None:
        self.what = what
        self.trees: FrozenSet[str] = frozenset(trees)
        self.writes = writes
        self.only_reads = only_reads
        self.restarts: FrozenSet[str] = frozenset(restarts)
        self.proc: asyncio.subprocess.Process | None = None
        self.ended = asyncio.Event()

    @property
    def only_restarts(self) -> bool:
        """Whether this is a restart of services in the directory, and not one that ends this process."""
        return not (self.writes or self.only_reads or _EVERY_TREE in self.trees)

    def end(self) -> None:
        if self in _IN_USE:
            _IN_USE.remove(self)
        self.ended.set()

    def end_after(self, children: Iterable[asyncio.subprocess.Process | None]) -> None:
        """End now, or, when one of its *children* outlived the attempt to stop it, as soon as they have ended."""
        alive = [child.wait() for child in children if child is not None and child.returncode is None]
        if not alive:
            self.end()
            return
        waiting = asyncio.gather(*alive, return_exceptions=True)
        _READING.add(waiting)
        waiting.add_done_callback(lambda task: (_READING.discard(task), self.end()))


#: Every use that runs now: copies, snapshots, and restarts of the services in a directory. One directory can have
#: several, because a snapshot and restarts do not exclude each other.
_IN_USE: List[_Use] = []

#: Stands for every directory.
_EVERY_TREE = "*"

#: What a full update of this machine is called.
_FULL_UPDATE = "the full update of this machine"

#: Component -> why it has no snapshot, until the job that wanted one has said so.
_NO_SNAPSHOT: Dict[str, str] = {}


def _uses_of(trees: Iterable[str]) -> List[_Use]:
    """The running uses of any of *trees*."""
    wanted = {_EVERY_TREE, *trees}
    return [use for use in _IN_USE if _EVERY_TREE in trees or not wanted.isdisjoint(use.trees)]


def no_snapshot(component: str, why: str) -> None:
    """Note why *component* has no snapshot, for ``snapshot_gap``."""
    logger.warning("snapshot: none of %s: %s", component, why)
    _NO_SNAPSHOT[component] = why


def snapshot_gap(component: str, snapshot: str | None) -> List[str]:
    """The step that says that a job has nothing to go back to, and why. Empty when it has its *snapshot*."""
    why = _NO_SNAPSHOT.pop(component, None)
    return [f"no snapshot, so a rollback cannot restore the earlier files: {why}"] if why and not snapshot else []


def remote_copy_args(ssh_key: str) -> List[str]:
    """The rsync arguments for a source on another machine: the ssh command, and an end for a stalled transfer.

    rsync's own limit covers a transfer in which nothing arrives any more, ssh's a connection that is never made.
    """
    ssh = f"ssh -i {ssh_key} -o StrictHostKeyChecking=accept-new -o ConnectTimeout={COPY_STALL_S}"
    return [f"--timeout={COPY_STALL_S}", "-e", ssh]


def _key(tree: object) -> str:
    return os.path.realpath(str(tree))


def _still_using(use: _Use) -> str:
    return f"{use.what} is still using this directory; try again when it has ended"


def copy_in_progress(tree: object, for_reading: bool = False) -> str | None:
    """Why no copy may write *tree* now, or, *for_reading*, why no snapshot of it may start. None when it may.

    A snapshot changes nothing for a service that restarts meanwhile. It is refused while something writes, and
    while whatever ends this process runs, because that would end the snapshot too.
    """
    uses = _uses_of([_key(tree)])
    if for_reading:
        uses = [use for use in uses if use.writes or use.only_reads or _EVERY_TREE in use.trees]
    return _still_using(uses[0]) if uses else None


async def _start_writing(trees: Iterable[object], what: str) -> _Use:
    """Take *trees* for a copy. It waits for restarts that run from them; for anything else it is refused."""
    keys = [_key(tree) for tree in trees]
    deadline = asyncio.get_running_loop().time() + COPY_WAIT_S
    while (uses := _uses_of(keys)) and all(use.only_restarts for use in uses):
        try:
            await asyncio.wait_for(uses[0].ended.wait(), timeout=deadline - asyncio.get_running_loop().time())
        except asyncio.TimeoutError:
            break
    if uses:
        raise CopyInProgress(f"not started: {_still_using(uses[0])}")
    use = _Use(what, keys, writes=True)
    _IN_USE.append(use)
    return use


@contextlib.asynccontextmanager
async def copy_window(trees: Iterable[object], what: str) -> AsyncIterator[None]:
    """Hold *trees* for a copy that the block makes and ends itself (#23746); ``CopyInProgress`` when it may not.

    When the block had to kill a child and the child outlived that, they stay taken until it has ended.
    """
    use = await _start_writing(trees, what)
    with note_killed() as killed:
        try:
            yield
        finally:
            use.end_after(killed)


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
    runs on, and *tree* stays taken until it ends; with *runs_on* False it is stopped instead. It leads a process
    group, so that stopping it also ends an ssh that outlived it and still holds its output open.
    """
    if runs_on:
        use = await _start_writing([tree], what)
    elif why := copy_in_progress(tree, for_reading=True):
        raise CopyInProgress(f"not started: {why}")
    else:
        use = _Use(what, [_key(tree)], only_reads=True)
        _IN_USE.append(use)
    try:
        use.proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, start_new_session=True
        )
        if not runs_on:
            stdout, _ = await communicate_or_kill(use.proc, timeout=timeout, process_group=True)
            use.end()
            return use.proc.returncode, stdout or b""
    except BaseException:
        use.end_after([use.proc])
        raise
    output = await communicate_or_leave_running(use.proc, what, timeout=timeout, on_end=use.end)
    return use.proc.returncode, output


async def _stopped(use: _Use) -> bool:
    """Stop *use*, which outlasted every limit. False when it did not end: its directory then stays taken."""
    if use.proc is not None:
        await kill_and_reap(use.proc, terminate_first=True, process_group=True)
    with contextlib.suppress(asyncio.TimeoutError):
        await asyncio.wait_for(use.ended.wait(), timeout=GRACE_SECONDS)
    return use.ended.is_set()


def _how_it_ended(use: _Use) -> str:
    if not use.writes or use.proc is None:  # nothing was written, or the copy reports its own result
        return "ended"
    returncode = use.proc.returncode
    return "ended; files copied completely" if returncode == 0 else f"failed (rc={returncode}); {NOT_COMPLETE}"


def _blocks_restart(use: _Use, units: AbstractSet[str]) -> bool:
    """Whether *units* may not start while *use* runs: it writes, it is about to end us, or it restarts one of them."""
    return use.writes or _EVERY_TREE in use.trees or not use.restarts.isdisjoint(units)


async def end_running_copies(
    trees: Iterable[object] | None, steps: List[str], units: AbstractSet[str] | None = None
) -> None:
    """Return when nothing uses any of *trees* (None: any directory), and note in *steps* how each use ended.

    With *units*, only what a restart of these units must not meet is waited for. One that outlasts the wait and
    cannot be stopped is named in *steps* and keeps its directory.
    """
    wanted = [_EVERY_TREE] if trees is None else [_key(tree) for tree in trees]
    stuck: List[_Use] = []
    while waiting_for := [
        use for use in _uses_of(wanted) if use not in stuck and (units is None or _blocks_restart(use, units))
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
            how = "stopped" if stopped else "could not be stopped" if use.proc else "had not ended"
            logger.error("%s did not end within %ss: %s", use.what, COPY_WAIT_S, how)
            steps.append(f"{use.what}: {how} after {COPY_WAIT_S}s" + (f"; {NOT_COMPLETE}" if use.writes else ""))


@contextlib.contextmanager
def _taken(trees: Iterable[str], what: str, restarts: Iterable[str] = ()) -> Iterator[None]:
    """Hold *trees* until the block ends, whatever else uses them now."""
    use = _Use(what, trees, restarts=restarts)
    _IN_USE.append(use)
    try:
        yield
    finally:
        use.end()


def full_update_running() -> bool:
    """Whether a full update of this machine holds the directories."""
    return any(use.what == _FULL_UPDATE for use in _IN_USE)


@contextlib.asynccontextmanager
async def full_update_window() -> AsyncIterator[None]:
    """Wait for every copy, then let none start while the update of this machine runs, which restarts us (#23746).

    Raises ``CopyInProgress`` when a copy cannot be ended, which the update would cut off half way, and when another
    full update runs.
    """
    if not full_update_running():
        await end_running_copies(None, [])
    if _IN_USE:
        raise CopyInProgress(f"not started: {_IN_USE[0].what} has not ended")
    with _taken([_EVERY_TREE], _FULL_UPDATE):
        yield


@contextlib.asynccontextmanager
async def restart_window(
    components: Iterable[str], restarts_us: bool, steps: List[str], units: Iterable[str] = ()
) -> AsyncIterator[None]:
    """Wait for the copies a restart must not meet, and let no new one start while the block restarts (#23746).

    *components* are those whose services, *units*, restart; each also runs from the shared library. It waits for a
    restart of one of them that somebody asked for, too. Restarting ourselves
    (*restarts_us*) would end everything that runs, whatever it uses, so it waits for all of it.
    """
    names = {unit.removesuffix(".service") for unit in units}
    trees = [_key(get_release_component_dir(component)) for component in {*components, "autobot_shared"}]
    await end_running_copies(None if restarts_us else trees, steps, None if restarts_us else names)
    with _taken([_EVERY_TREE] if restarts_us else trees, "a restart of its services", names):
        yield  # no await since the wait ended, so nothing came between


def _is_this_machine(host: str) -> bool:
    """Whether *host* may be this machine, which it also may be when our own addresses could not be read.

    Unlike ``is_local_ip`` it counts overlay and bridge addresses too. That function is asked only about a name:
    for an address it would run ``ip`` once more, on the event loop, to say no.
    """
    own = get_local_ips()
    if host in own or all(address is None or address.is_loopback for address in map(_ipv4, own)):
        return True
    address = _ipv4(host)
    return is_local_ip(host) if address is None else address.is_loopback


def _ipv4(text: str) -> ipaddress.IPv4Address | None:
    try:
        return ipaddress.IPv4Address(text)
    except ValueError:
        return None


def _agreed_or_refused(in_the_way: Sequence[_Use]) -> None:
    if in_the_way:
        raise ServiceActionRefused(f"not done now: {in_the_way[0].what} is still running; try again when it has ended")


def refuse_actions_during_copies(
    units_of: Mapping[str, Sequence[str]], own_units: Sequence[str], units_unknown_of: Iterable[str] = ()
) -> None:
    """From now on, refuse a service action on this machine that would meet a running copy (#23746).

    *units_of* names the units that run from each component, and *units_unknown_of* the components of which some unit
    is not known: a unit that nothing names may be theirs. Stopping one is harmless to a copy, but whatever ends one of
    *own_units*, the names of this process's unit, ends everything. The directories stay taken while the action runs,
    so no copy starts meanwhile. A second action on the same unit is refused too, a stop included: the restart that
    runs would start the unit again.
    """
    unnamed = set(units_unknown_of)
    named = {unit for its_units in units_of.values() for unit in its_units}

    @contextlib.contextmanager
    def guard(host: str | None, action: str, units: Sequence[str]) -> Iterator[None]:
        names = {unit.removesuffix(".service") for unit in units}
        ends_us = action in ("stop", "restart") and not names.isdisjoint(own_units)
        components = {name for name, its_units in units_of.items() if not names.isdisjoint(its_units)}
        if not names <= named:
            components |= unnamed
        concerned = ends_us or (action in ("start", "restart", "stop") and components)
        if not concerned or not (host is None or _is_this_machine(host)):
            yield
            return
        if action == "stop" and not ends_us:
            _agreed_or_refused([use for use in _IN_USE if not use.restarts.isdisjoint(names)])
            yield
            return
        trees = [_EVERY_TREE] if ends_us else [_key(get_release_component_dir(name)) for name in components]
        _agreed_or_refused([use for use in _uses_of(trees) if ends_us or _blocks_restart(use, names)])
        with _taken(trees, f"the {action} of {', '.join(sorted(names))}", names):
            yield

    guard_service_actions_with(guard)
