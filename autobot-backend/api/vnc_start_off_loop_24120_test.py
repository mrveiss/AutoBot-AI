# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The VNC server is started off the event loop, and never twice at once (#24120)."""

from __future__ import annotations

import asyncio
import subprocess
import threading
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from api import vnc_manager

#: How long the stand-in start takes: long enough for a second request to reach it.
_START_TAKES = 0.2


class _Desktop:
    """Stands in for the programs: whether the server runs, and who started it on which thread."""

    def __init__(self) -> None:
        self.running = False
        self.threads: list[int] = []
        self.at_once = self.most_at_once = 0
        self._count = threading.Lock()

    def start(self) -> dict[str, str]:
        with self._count:
            self.threads.append(threading.get_ident())
            self.at_once += 1
            self.most_at_once = max(self.most_at_once, self.at_once)
        time.sleep(_START_TAKES)
        with self._count:
            self.at_once -= 1
        self.running = True
        return {"status": "started", "message": "VNC server started successfully"}


@pytest.fixture
def desktop(monkeypatch) -> _Desktop:
    """No program is run: the checks, the stop commands and the start are all stood in for."""
    stand_in = _Desktop()
    stopped = MagicMock(returncode=0, communicate=AsyncMock(return_value=(b"", b"")))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=stopped))
    monkeypatch.setattr(vnc_manager, "start_vnc_server", stand_in.start)
    monkeypatch.setattr(vnc_manager, "is_vnc_running", lambda: stand_in.running)
    monkeypatch.setattr(vnc_manager, "vnc_start_refusal", lambda: None)
    monkeypatch.setattr(vnc_manager.TimingConstants, "STANDARD_DELAY", 0)
    monkeypatch.setattr(vnc_manager, "_vnc_start_lock", asyncio.Lock(), raising=False)  # one per event loop
    return stand_in


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["ensure_vnc_running", "restart_vnc_server"])
async def test_the_start_runs_on_another_thread(desktop: _Desktop, endpoint: str) -> None:
    answer = await getattr(vnc_manager, endpoint)(admin_check=True)

    assert answer["status"] == "started"
    assert len(desktop.threads) == 1
    assert desktop.threads[0] != threading.get_ident()


@pytest.mark.asyncio
async def test_two_requests_for_a_stopped_server_start_it_once(desktop: _Desktop) -> None:
    answers = await asyncio.gather(
        vnc_manager.ensure_vnc_running(admin_check=True), vnc_manager.ensure_vnc_running(admin_check=True)
    )

    assert sorted(answer["status"] for answer in answers) == ["running", "started"]
    assert len(desktop.threads) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "endpoints",
    [("restart_vnc_server", "restart_vnc_server"), ("restart_vnc_server", "ensure_vnc_running")],
    ids=["two restarts", "a restart and an ensure"],
)
async def test_starts_do_not_overlap(desktop: _Desktop, endpoints: tuple[str, str]) -> None:
    await asyncio.gather(*(getattr(vnc_manager, name)(admin_check=True) for name in endpoints))

    assert desktop.most_at_once == 1


@pytest.mark.asyncio
async def test_a_cancelled_caller_keeps_the_lock_until_the_start_has_ended(desktop: _Desktop) -> None:
    caller = asyncio.create_task(vnc_manager.ensure_vnc_running(admin_check=True))
    while not desktop.threads:
        await asyncio.sleep(0.01)

    caller.cancel()
    await asyncio.sleep(_START_TAKES / 10)
    caller.cancel()  # a second cancel releases nothing either
    with pytest.raises(asyncio.CancelledError):
        await caller

    assert desktop.at_once == 0  # the caller, which holds the lock, ended only after the start did


def test_what_the_server_program_printed_is_not_in_the_answer(monkeypatch) -> None:
    failed = subprocess.CompletedProcess([], 1, b"", b"cannot read /home/user/.Xauthority")
    monkeypatch.setattr(vnc_manager, "vnc_start_refusal", lambda: None)
    monkeypatch.setattr(subprocess, "run", MagicMock(return_value=failed))

    answer = vnc_manager.start_vnc_server()

    assert answer == {"status": "error", "message": "VNC server failed to start; the log says why."}
