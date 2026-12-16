# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The processes of a PTY shell: its group, recorded at spawn, and its session, signalled on demand (#23221).

A PTY shell is spawned with ``preexec_fn=os.setsid``, so it leads a session and a group, both numbered by its pid. That
number is recorded when the shell starts: the group outlives the shell while a member runs, so it can still be
signalled after the leader has exited, and it is never recovered from a pid that may since have been reused.
"""

import os
from typing import Optional

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


def _killpg(pgid: int, sig: int, session_id: str) -> bool:
    try:
        os.killpg(pgid, sig)
        return True
    except ProcessLookupError:  # every member already exited: the race was lost, nothing is left to kill
        logger.debug("Process group %s of PTY %s already gone", pgid, session_id)
    except Exception as e:
        logger.error("Error signalling process group %s of PTY %s: %s", pgid, session_id, e)
    return False


def _session_members(sid: int) -> list[int]:
    """The pids of session *sid* (Linux ``/proc``): with job control (``set -m``) each job leads a group of its own."""
    members = []
    try:
        names = os.listdir("/proc")
    except OSError:
        return members
    for name in names:
        try:
            with open(f"/proc/{name}/stat", encoding="utf-8") as stat:
                fields = stat.read().rsplit(")", 1)[1].split()  # state, ppid, pgrp, session
        except (OSError, IndexError):
            continue
        if name.isdigit() and int(fields[3]) == sid:
            members.append(int(name))
    return members


def _kill_session_members(sid: int, sig: int, session_id: str) -> bool:
    killed = False
    for pid in _session_members(sid):
        try:
            os.kill(pid, sig)
            killed = True
        except ProcessLookupError:  # exited since it was listed
            continue
        except Exception as e:
            logger.error("Error signalling process %s of PTY %s: %s", pid, session_id, e)
    return killed


def kill_group(pgid: Optional[int], sig: int, session_id: str) -> bool:
    """Signal the group *pgid* and every process of the session it leads; False if nothing was there to signal.

    *pgid* is the number recorded while the leader was unreaped. The kernel does not reuse a pid while any process of
    its group or session lives, so it names the same processes until the last of them exits; after that the group is
    gone (ESRCH, not an error here). Only a pid counter wrapping around since then could name another group: a residual,
    accepted risk. Never the backend's own group.
    """
    if pgid is None:
        return False
    if pgid == os.getpgrp():
        logger.error("Refusing to signal PTY %s: its group is the backend's own", session_id)
        return False
    signalled = _killpg(pgid, sig, session_id)
    return _kill_session_members(pgid, sig, session_id) or signalled
