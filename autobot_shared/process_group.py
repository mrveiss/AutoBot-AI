# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Process-group primitives: the one home for "is the group gone" and "stop the whole group".

A caller spawns with ``start_new_session=True``, so the child's pid is its process-group id and
every grandchild (ansible's forks and ssh children, ``npm run dev``'s vite) shares it. Stopping
only the leader orphans them; checking only the leader misses a survivor.

The async group kill is ``autobot_shared.subprocess_reap.kill_and_reap(process_group=True,
terminate_first=True)`` (#14524, #19475, #20924); it and the startup coordinator's synchronous stop
(#19496) both read :func:`process_group_is_dead` from here.
"""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import time
from pathlib import Path
from typing import Callable, Optional

#: Where the kernel lists processes; without it (not Linux) no group is taken for zombies only.
_PROC = Path("/proc")


class ProcessGroupSurvivedError(RuntimeError):
    """A process group still has a member after SIGKILL and the grace period (#19898)."""

    def __init__(self, pgid: int) -> None:
        super().__init__(f"process group {pgid} survived SIGKILL")
        self.pgid = pgid


def process_group_is_dead(pgid: int) -> bool:
    """True if no process remains in *pgid*. Signal 0 sends nothing: an existence-only probe."""
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        # A process with this pgid exists but signalling it is refused (e.g. uid mismatch): not dead.
        return False
    return False


def boot_id() -> Optional[str]:
    """The kernel's id of this boot; None where /proc cannot be read."""
    try:
        return (_PROC / "sys/kernel/random/boot_id").read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def process_start_id(pid: int) -> Optional[str]:
    """``<boot id>:<start ticks>`` of *pid*, or None where /proc cannot tell (#19898).

    Compare it exactly: it tells one process from a later holder of the same pid. Ticks (field 22 of ``stat``)
    do not move with the clock, and restart at a reboot, which the boot id covers.
    """
    boot = boot_id()
    try:
        # The name may hold spaces and parentheses: what follows the last ")" starts at field 3.
        stat = (_PROC / str(pid) / "stat").read_text(encoding="utf-8", errors="replace")
        ticks = stat.rpartition(")")[2].split()[19]
    except (OSError, IndexError):
        return None
    return f"{boot}:{ticks}" if boot else None


def _only_zombies_left(pgid: int) -> bool:
    """True when every thread listed for *pgid* is a zombie. Signal 0 still succeeds for those; they run nothing.

    Threads, not processes: a process whose main thread has exited shows as a zombie while another thread runs.
    """
    states = []
    for stat in _PROC.glob("[0-9]*/task/[0-9]*/stat"):
        try:
            # "pid (name) state ppid pgrp ...": the name may hold spaces and parentheses, so split after it.
            fields = stat.read_text(encoding="utf-8", errors="replace").rpartition(")")[2].split()
        except (FileNotFoundError, ProcessLookupError):
            continue  # it went away while we looked
        except OSError:
            return False  # cannot be read, so it may still run
        if len(fields) > 2 and fields[2] == str(pgid):
            states.append(fields[0])
    return bool(states) and all(state == "Z" for state in states)


def process_group_is_running(pgid: int) -> bool:
    """True when *pgid* holds something that can still run: a member that is not a zombie."""
    if process_group_is_dead(pgid):
        return False
    return not (_only_zombies_left(pgid) or process_group_is_dead(pgid))  # it may have gone while we looked


def _wait_until_dead(pgid: int, reap: Callable[[], object], timeout_s: float) -> bool:
    """Poll the whole group for up to *timeout_s*, calling *reap* first each time; True once it is gone."""
    deadline = time.monotonic() + timeout_s
    while True:
        reap()  # an unreaped leader is a zombie that still "belongs" to the group
        if process_group_is_dead(pgid):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)


def _stop_group(pgid: int, reap: Callable[[], object], grace_s: float) -> None:
    """SIGTERM, then SIGKILL after *grace_s*; :class:`ProcessGroupSurvivedError` if something still runs."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(pgid, sig)
        except ProcessLookupError:
            break
        if _wait_until_dead(pgid, reap, grace_s):
            break
    reap()
    if process_group_is_running(pgid):
        raise ProcessGroupSurvivedError(pgid)


def stop_process_group(process: subprocess.Popen, grace_s: float = 5.0) -> bool:
    """SIGTERM, then SIGKILL after *grace_s*, the WHOLE group of *process*; False if it was already gone.

    The group is signalled even when the leader has exited: a grandchild can outlive it. Raises
    :class:`ProcessGroupSurvivedError` when a member can still run at the end, so True always means stopped.
    """
    if process.poll() is not None and process_group_is_dead(process.pid):
        return False
    _stop_group(process.pid, process.poll, grace_s)
    return True


def stop_process_group_id(pgid: int, grace_s: float = 5.0) -> bool:
    """:func:`stop_process_group` for a group this process did not start, known only by its id (#19898)."""
    if pgid <= 1:
        raise ValueError(f"not a process group of ours: {pgid}")  # 0 is the caller's own group
    if process_group_is_dead(pgid):
        return False
    _stop_group(pgid, lambda: None, grace_s)
    return True


async def wait_for_process_group_death(pgid: int, timeout_s: float) -> bool:
    """Poll :func:`process_group_is_dead` for up to *timeout_s* seconds (#14524).

    Checks the GROUP, not the one pid asyncio tracks: a sibling can outlive the leader.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    poll_s = min(0.1, timeout_s) if timeout_s > 0 else 0.05
    while True:
        if process_group_is_dead(pgid):
            return True
        if loop.time() >= deadline:
            return process_group_is_dead(pgid)
        await asyncio.sleep(poll_s)
