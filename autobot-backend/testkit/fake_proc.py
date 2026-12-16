# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A fake ``/proc`` for the PTY process-group tests: no real process of the host is ever looked up or signalled."""

import os

from services import pty_process_group


def fake_proc(monkeypatch, procs: dict, own_group: int | None = None) -> dict:
    """Serve *procs* (``pid -> (pgrp, session, start time)``) as the process table; the dict may change afterwards.

    The backend itself is readable too, in its own group unless *own_group* says it is not (a foreign pid namespace).
    """

    def _stat(pid: str):
        # own_group=None: the backend is in the group it really has; the start time 1 is arbitrary, nothing compares it
        if pid == str(os.getpid()) and int(pid) not in procs:
            return ["S", "1", str(os.getpgrp() if own_group is None else own_group), "1"] + ["0"] * 15 + ["1"]
        if not pid.isdigit() or int(pid) not in procs:
            return None
        pgrp, session, started = procs[int(pid)]
        fields = ["S", "1", str(pgrp), str(session)] + ["0"] * 15 + [str(started)]
        return fields

    monkeypatch.setattr(pty_process_group, "_list_pids", lambda: [str(pid) for pid in procs])
    monkeypatch.setattr(pty_process_group, "_stat", _stat)
    return procs
