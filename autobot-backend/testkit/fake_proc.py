# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A fake ``/proc`` for the PTY process-group tests: no real process of the host is ever looked up or signalled."""

from services import pty_process_group


def fake_proc(monkeypatch, procs: dict) -> dict:
    """Serve *procs* (``pid -> (pgrp, session, start time)``) as the process table; the dict may change afterwards."""

    def _stat(pid: str):
        if not pid.isdigit() or int(pid) not in procs:
            return None
        pgrp, session, started = procs[int(pid)]
        fields = ["S", "1", str(pgrp), str(session)] + ["0"] * 15 + [str(started)]
        return fields

    monkeypatch.setattr(pty_process_group, "_list_pids", lambda: [str(pid) for pid in procs])
    monkeypatch.setattr(pty_process_group, "_stat", _stat)
    return procs
