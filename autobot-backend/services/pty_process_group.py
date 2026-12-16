# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The process group of a PTY shell: recorded while its leader is unreaped, signalled whenever it is wanted (#23221)."""

import os
from typing import Any, Optional

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


def group_of(process: Any) -> Optional[int]:
    """The group id of *process* while its leader is unreaped, else None (a reaped pid may name something else).

    Never the backend's own group. Call it before any wait: the group id is the leader's pid, and the kernel hands a
    pid out again only once no process of that group is left.
    """
    if process is None or process.poll() is not None:
        return None
    try:
        pgid = os.getpgid(process.pid)
    except OSError:  # the leader went between the poll and now
        return None
    if pgid == os.getpgrp():
        logger.error("Refusing to signal process group %s: it is the backend's own", pgid)
        return None
    return pgid


def kill_group(pgid: Optional[int], sig: int, session_id: str) -> bool:
    """Signal group *pgid*; False if there is none to signal. A group that already ended is not an error.

    A *pgid* recorded while its leader was unreaped is safe to signal later: the kernel does not reuse that pid while
    any member of the group lives, and once none is left the signal fails with ESRCH. Only a pid counter that wraps
    around between the last member's exit and this call could name another group (a residual, accepted risk).
    """
    if pgid is None:
        return False
    try:
        os.killpg(pgid, sig)
        return True
    except ProcessLookupError:  # every member already exited: the race was lost, nothing is left to kill
        logger.debug("Process group %s of PTY %s already gone", pgid, session_id)
    except Exception as e:
        logger.error("Error signalling process group %s of PTY %s: %s", pgid, session_id, e)
    return False
