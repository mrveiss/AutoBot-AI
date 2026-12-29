# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Stop an asyncio subprocess whose wait timed out (#18056).

``asyncio.wait_for(process.communicate(), timeout=...)`` cancels the wait, not the
child: the process keeps running, and a caller that returns the timeout result
leaves it behind. Callers that start one child per request would stack them.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import os
import signal
from contextvars import ContextVar
from typing import Any, Iterator

from autobot_shared.logging_manager import get_logger
from autobot_shared.process_group import wait_for_process_group_death
from autobot_shared.ssot_config import config

logger = get_logger(__name__)

#: Seconds a SIGTERM may take, and a bounded final wait may last (AUTOBOT_TIMEOUT_SUBPROCESS_SHORT).
GRACE_SECONDS = config.timeout.subprocess_short
_READ_CHUNK_BYTES = 64 * 1024

#: Seconds between the two signals of the ``timeout`` that :func:`sudo_argv_within` runs as root.
_ROOT_KILL_AFTER_S = 5
#: The exit codes of that ``timeout`` when it ended the command: with SIGTERM, or with SIGKILL after it.
#: ``sudo`` passes the second on by ending itself with the same signal, which reads as -9 here.
_STOPPED_BY_ROOT_TIMEOUT = (124, 137, -9)

_KILLED: ContextVar[list[asyncio.subprocess.Process] | None] = ContextVar("killed_children", default=None)


@contextlib.contextmanager
def note_killed() -> Iterator[list[asyncio.subprocess.Process]]:
    """Collect the children that :func:`kill_and_reap` stops within the block, in this task or one it starts.

    One whose ``returncode`` is still None afterwards outlived the kill, and may still do what it was started for.
    """
    killed: list[asyncio.subprocess.Process] = []
    token = _KILLED.set(killed)
    try:
        yield killed
    finally:
        _KILLED.reset(token)


def sudo_argv_within(seconds: float, *command: str) -> list[str]:
    """``sudo`` argv for *command* in which root itself ends the command before *seconds* have passed (#23744).

    A command that ``sudo`` runs as root cannot be stopped from here: the signal is refused, or it ends ``sudo``
    alone. Its limit is therefore set inside, early enough that a caller who waits *seconds* sees the end. A
    ``systemctl restart`` needs none: systemd owns that job, and stopping the client would not end it.

    Raises ``ValueError`` when *seconds* leaves no room for that end.
    """
    limit = math.floor(seconds) - _ROOT_KILL_AFTER_S - 1
    if limit < 1:
        raise ValueError(f"{seconds}s is too short: root needs {_ROOT_KILL_AFTER_S}s to end the command before it")
    return ["sudo", "timeout", f"--kill-after={_ROOT_KILL_AFTER_S}", str(limit), *command]


def _signal(process: asyncio.subprocess.Process, sig: int, process_group: bool) -> None:
    """Send *sig* (SIGTERM or SIGKILL) to the child, or its whole group; a child already gone is no error.

    A signal may be refused when the child runs as another user (``sudo``). That is logged, not raised: the
    caller is already handling a timeout, and must report that rather than a ``PermissionError`` (#23741).
    A group id of 1 or less is refused here: ``killpg(1)`` signals every process this user may signal.
    """
    if process_group and process.pid <= 1:
        raise ValueError(f"refusing to signal process group {process.pid}")
    try:
        if process_group:
            os.killpg(process.pid, sig)
        elif process.returncode is None:
            process.terminate() if sig == signal.SIGTERM else process.kill()
    except ProcessLookupError:
        pass
    except PermissionError:
        logger.warning("Not permitted to signal pid %s (it runs as another user); it is left running", process.pid)


async def _wait_leader(process: asyncio.subprocess.Process, grace: float) -> bool:
    """Wait up to *grace* seconds for the child to exit; False on timeout."""
    try:
        await asyncio.wait_for(process.wait(), timeout=grace)
    except asyncio.TimeoutError:
        return False
    return True


async def _exited_after_sigterm(process: asyncio.subprocess.Process, process_group: bool, grace: float) -> bool:
    """SIGTERM the child (or its group) and report whether everything exited within *grace* seconds in all.

    For a group the whole group is probed (signal 0), not just the leader: a leader that dies on
    SIGTERM while a sibling ignores it must still get the SIGKILL (#14524, #19475).
    """
    deadline = asyncio.get_running_loop().time() + grace  # one budget for the leader wait and the group probe
    _signal(process, signal.SIGTERM, process_group)
    leader_gone = await _wait_leader(process, grace)
    if not process_group:
        return leader_gone
    remaining = max(0.0, deadline - asyncio.get_running_loop().time())
    return await wait_for_process_group_death(process.pid, remaining)


async def _reap(process: asyncio.subprocess.Process, bounded: bool, grace: float) -> None:
    """Wait for the killed child; when *bounded*, give up after *grace* seconds and say so."""
    if not bounded:
        await process.wait()
    elif await _wait_leader(process, grace):
        return
    elif process.returncode is not None:  # ``wait()`` also waits for the pipes, which a descendant can hold open
        logger.warning("Killed pid %s exited, but its pipes were still open after %.1fs", process.pid, grace)
    else:
        logger.warning(
            "Killed pid %s was not reaped within %.1fs; leaving it to the loop's child watcher", process.pid, grace
        )


async def kill_and_reap(
    process: asyncio.subprocess.Process,
    *,
    process_group: bool = False,
    terminate_first: bool = False,
    bounded: bool = True,
    grace: float = GRACE_SECONDS,
) -> None:
    """Stop *process* if it is still running and wait for it to exit, so no zombie is left.

    *process_group* signals the whole group instead, even when the leader has already exited
    (a backgrounded child outlives its shell). The child must lead its own group
    (``start_new_session=True``), which makes its pid the group id.

    *terminate_first* sends SIGTERM and gives the child *grace* seconds before SIGKILL, for a
    child that should flush on a lifecycle stop. With *process_group* the whole group must be
    gone within *grace* (a sibling that ignores SIGTERM earns the SIGKILL), and a group that
    survives SIGKILL is logged as an error (#14524, #19475). *bounded*, the default, limits the
    final wait to *grace* seconds, so no caller hangs on a child stuck in uninterruptible sleep;
    a wait that times out is logged as a warning. It was opt-in, and four timeout paths had
    forgotten it (#20924). Pass ``bounded=False`` only where waiting forever is intended.
    """
    if process.returncode is not None and not process_group:
        return  # already exited and reaped: nothing to signal, nothing to wait for
    if (killed := _KILLED.get()) is not None:
        killed.append(process)
    if terminate_first and await _exited_after_sigterm(process, process_group, grace):
        return
    _signal(process, signal.SIGKILL, process_group)
    await _reap(process, bounded, grace)
    if terminate_first and process_group and not await wait_for_process_group_death(process.pid, grace):
        logger.error("Process group %d survived SIGKILL after %.1fs grace (#14524)", process.pid, grace)


async def kill_reap_and_drain(process: asyncio.subprocess.Process) -> None:
    """Kill a timed-out child and reap it without hanging on a descendant that holds its pipes (#20924).

    The pipes are drained while the kill is reaped: a descendant blocked writing to an unread pipe
    would otherwise keep ``wait()`` pending. Both waits are bounded, so the caller always returns.
    """
    drain = asyncio.ensure_future(process.communicate())
    try:
        await kill_and_reap(process, bounded=True)
        await asyncio.wait({drain}, timeout=GRACE_SECONDS)
    finally:
        drain.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await drain


async def communicate_or_kill(
    process: asyncio.subprocess.Process, *, timeout: float | None, input: bytes | None = None, **stop: Any
) -> tuple[bytes, bytes]:
    """``process.communicate()`` within *timeout* seconds; the child is stopped when the wait ends early (#23741).

    On a timeout or a cancelled caller the child is stopped with :func:`kill_and_reap`, which gets the *stop*
    options, and the ``TimeoutError`` or ``CancelledError`` is re-raised for the caller to handle. A command that
    ``sudo`` started as root is beyond this process's reach: give it a limit of its own (:func:`sudo_argv_within`).
    """
    pending = process.communicate() if input is None else process.communicate(input=input)
    try:
        return await asyncio.wait_for(pending, timeout=timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        await kill_and_reap(process, **stop)
        raise


async def communicate_within(
    process: asyncio.subprocess.Process, *, timeout: float, **stop: Any
) -> tuple[bytes, bytes]:
    """:func:`communicate_or_kill` for a :func:`sudo_argv_within` command: root's own limit is a timeout too."""
    output = await communicate_or_kill(process, timeout=timeout, **stop)
    if process.returncode in _STOPPED_BY_ROOT_TIMEOUT:
        raise asyncio.TimeoutError
    return output


async def _read_capped(stream: asyncio.StreamReader, limit: int) -> tuple[bytes, bool]:
    """Read *stream* to its end, keeping at most *limit* bytes; the flag says whether more was dropped."""
    kept = bytearray()
    dropped = False
    while chunk := await stream.read(_READ_CHUNK_BYTES):
        room = limit - len(kept)
        kept += chunk[:room]
        dropped = dropped or len(chunk) > room
    return bytes(kept), dropped


async def communicate_capped(process: asyncio.subprocess.Process, limit: int) -> tuple[bytes, bytes, bool]:
    """``process.communicate()`` that keeps at most *limit* bytes of each of stdout and stderr (#23786).

    The rest is read and dropped, so the child is never blocked on a full pipe. The flag says whether
    anything was dropped. Both streams must be pipes.
    """
    if process.stdout is None or process.stderr is None:
        raise ValueError("communicate_capped needs stdout and stderr pipes")
    out, err, _ = await asyncio.gather(
        _read_capped(process.stdout, limit), _read_capped(process.stderr, limit), process.wait()
    )
    return out[0], err[0], out[1] or err[1]


async def wait_or_kill(process: asyncio.subprocess.Process, *, timeout: float | None, **stop: Any) -> int:
    """``process.wait()`` within *timeout* seconds; stops the child as :func:`communicate_or_kill` does (#23741)."""
    try:
        return await asyncio.wait_for(process.wait(), timeout=timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        await kill_and_reap(process, **stop)
        raise
