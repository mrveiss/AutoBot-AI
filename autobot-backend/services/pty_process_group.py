# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The processes of a PTY shell: its group and session, recorded at spawn and verified before every signal (#23221).

A PTY shell is spawned with ``preexec_fn=os.setsid``, so it leads a session and a group, both numbered by its pid. The
number and the leader's start time are recorded when the shell starts: the group outlives the shell while a member
runs, so it can still be signalled after the leader exited. A pid number can be handed out again once no process of the
group is left, so a signal goes only to processes that are verifiably the shell's: in the group (or, for a fence, the
session) and started no earlier than the shell, and the process numbered like the leader only if it IS the leader.
A pid counter wrapping around after the shell's group is gone is a residual risk that is accepted (a reused-number
leader that has exited leaves its children verifiable).
"""

import os
import signal
from typing import Optional

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

_STARTTIME = 19  # field 22 of /proc/<pid>/stat, counted from the field after the command name (the state is 0)


def _list_pids() -> list[str]:
    try:
        return os.listdir("/proc")
    except OSError:
        return []


def _stat(pid: str) -> Optional[list[str]]:
    """The fields of ``/proc/<pid>/stat`` after the command name (state, ppid, pgrp, session, ...), or None."""
    if not pid.isdigit():
        return None
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as stat:
            fields = stat.read().rsplit(")", 1)[1].split()
    except (OSError, IndexError):
        return None
    return fields if len(fields) > _STARTTIME else None


def _start_time(pid: object) -> Optional[int]:
    fields = _stat(str(pid))
    return int(fields[_STARTTIME]) if fields else None


def _kill_pid(pid: int, sig: int, session_id: str) -> bool:
    try:
        os.kill(pid, sig)
        return True
    except ProcessLookupError:  # exited since it was listed
        return False
    except Exception as e:
        logger.error("Error signalling process %s of PTY %s: %s", pid, session_id, e)
        return False


def _killpg(pgid: int, sig: int, session_id: str) -> bool:
    try:
        os.killpg(pgid, sig)
        return True
    except ProcessLookupError:  # every member already exited: the race was lost, nothing is left to kill
        logger.debug("Process group %s of PTY %s already gone", pgid, session_id)
    except Exception as e:
        logger.error("Error signalling process group %s of PTY %s: %s", pgid, session_id, e)
    return False


class ShellGroup:
    """The group and session of one PTY shell, as recorded at its spawn."""

    def __init__(self, pgid: object, since: Optional[int], session_id: str) -> None:
        self.pgid, self.since, self.session_id = pgid, since, session_id
        self.fence_swept = False  # a whole-session SIGKILL already went out: closing scans once

    @classmethod
    def of_leader(cls, pid: object, session_id: str) -> "ShellGroup":
        """The group of the shell *pid* just spawned with ``setsid`` (its pid numbers both group and session).

        Without a start time (``/proc`` unreadable, or a pid namespace that is not the backend's own) nothing can be
        verified, so a signal to a group whose leader is gone fails closed.
        """
        own = _stat(str(os.getpid()))
        in_our_namespace = own is not None and int(own[2]) == os.getpgrp()
        return cls(pid, _start_time(pid) if in_our_namespace else None, session_id)

    def members(self, whole_session: bool = False) -> list[tuple[int, int]]:
        """``(pid, pgrp)`` of the verified processes: in the group (or session), not older than the shell.

        A process numbered like the leader that is not the leader means the number was handed out again, which the
        kernel does only once the shell's group and session are empty: then nothing is verified.
        """
        if self.since is None:
            return []
        found, foreign = [], False
        for name in _list_pids():
            fields = _stat(name)
            if fields is None:
                continue
            pid, pgrp, started = int(name), int(fields[2]), int(fields[_STARTTIME])
            if pid == self.pgid and started != self.since:
                foreign = True
            elif started >= self.since and (pgrp == self.pgid or (whole_session and int(fields[3]) == self.pgid)):
                found.append((pid, pgrp))
        return [] if foreign else found

    def sweep(self, leader_alive: bool = False) -> None:
        """SIGKILL everything of the shell's session as it closes; never raises, a failed sweep is a debug line."""
        try:
            self.send(signal.SIGKILL, whole_session=True, leader_alive=leader_alive)
        except Exception as e:
            logger.debug("Could not sweep the process group of PTY %s: %s", self.session_id, e)

    def send(self, sig: int, whole_session: bool = False, leader_alive: bool = False) -> bool:
        """Signal the shell's group, and with *whole_session* every verified process of its session (jobs of
        ``set -m`` lead groups of their own). False if there is nothing to signal, or this is the backend's own group.

        While the leader is unreaped its pid, so the group number, cannot have been handed out again: the group is
        signalled without a ``/proc`` look-up. Once it is gone only verified members are signalled. A fence that finds
        none leaves nothing for the close that follows to sweep; one that found some leaves it a second pass, for what
        forked between the scan and the kill.
        """
        if self.fence_swept:
            return False
        if self.pgid in (os.getpgrp(), os.getsid(0), os.getpid()):
            logger.error("Refusing to signal PTY %s: its group is the backend's own", self.session_id)
            return False
        members = self.members(whole_session) if whole_session or not leader_alive else []
        if not (members or leader_alive):
            self.fence_swept = whole_session and sig == signal.SIGKILL
            return False
        sent = _killpg(self.pgid, sig, self.session_id)
        for pid, pgrp in members:
            if pgrp != self.pgid:  # a job of its own group
                sent = _kill_pid(pid, sig, self.session_id) or sent
        return sent
