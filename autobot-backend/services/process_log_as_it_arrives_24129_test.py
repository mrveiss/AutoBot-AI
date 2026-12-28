# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The output of a process is in its log while it runs, and a timeout keeps it (#24129).

Real child processes; only the database is stood in, by one row.
"""

from __future__ import annotations

import asyncio
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from models.process_run import ProcessRunStatus
from services import process_adapter_service
from services.process_adapter_service import ProcessAdapterService

_WAIT_SECONDS = 30


@pytest.fixture
def run(tmp_path, monkeypatch):
    """(service, row) for one queued run whose log goes to a directory of the test."""
    monkeypatch.setattr(process_adapter_service, "resolve_logs_dir", lambda: tmp_path / "logs")
    row = SimpleNamespace(
        status=ProcessRunStatus.QUEUED.value, command="sh", args=[], timeout_seconds=_WAIT_SECONDS, log_path=None
    )

    @asynccontextmanager
    async def session():
        yield SimpleNamespace(get=AsyncMock(return_value=row), commit=AsyncMock())

    return ProcessAdapterService(session_factory=session), row


async def _until_logged(row, text: str) -> None:
    async def look() -> None:
        while not (row.log_path and text in await asyncio.to_thread(Path(row.log_path).read_text, encoding="utf-8")):
            await asyncio.sleep(0.01)

    await asyncio.wait_for(look(), timeout=_WAIT_SECONDS)


@pytest.mark.asyncio
async def test_the_log_holds_the_output_while_the_process_runs(run, tmp_path) -> None:
    service, row = run
    go_on = tmp_path / "go-on"
    row.args = ["-c", 'echo first; until [ -e "$0" ]; do sleep 0.01; done; echo second >&2', str(go_on)]
    running = asyncio.ensure_future(service._run_process(uuid.uuid4(), "agent"))
    await _until_logged(row, "first")
    assert row.status == ProcessRunStatus.RUNNING.value
    go_on.touch()
    await running
    logged = await asyncio.to_thread(Path(row.log_path).read_text, encoding="utf-8")
    assert logged == "first\nsecond\n"
    assert (row.status, row.exit_code, row.log_excerpt) == (ProcessRunStatus.COMPLETED.value, 0, "first\nsecond\n")


@pytest.mark.asyncio
async def test_a_timeout_keeps_what_was_printed_and_says_so(run, monkeypatch) -> None:
    service, row = run
    row.args = ["-c", "printf before; exec sleep 600"]

    async def printed_then_out_of_time(waiting, timeout):
        assert timeout == float(_WAIT_SECONDS)
        waiting.close()
        await _until_logged(row, "before")
        raise asyncio.TimeoutError

    clock = SimpleNamespace(**{**vars(asyncio), "wait_for": printed_then_out_of_time})
    monkeypatch.setattr(process_adapter_service, "asyncio", clock)
    await service._run_process(uuid.uuid4(), "agent")
    assert row.log_excerpt == "before\ntimeout exceeded\n"
    assert (row.status, row.exit_code, row.signal) == (ProcessRunStatus.TIMED_OUT.value, None, "SIGKILL")


@pytest.mark.asyncio
async def test_a_process_that_cannot_start_says_so_in_its_log(run) -> None:
    service, row = run
    row.command = "no-such-command-24129"
    await service._run_process(uuid.uuid4(), "agent")
    assert row.status == ProcessRunStatus.FAILED.value
    assert "Internal process runner error\n" == await asyncio.to_thread(Path(row.log_path).read_text, encoding="utf-8")


@pytest.mark.asyncio
async def test_a_failing_process_keeps_its_exit_code_and_output(run) -> None:
    service, row = run
    row.args = ["-c", "echo why >&2; exit 3"]
    await service._run_process(uuid.uuid4(), "agent")
    assert (row.status, row.exit_code, row.log_excerpt) == (ProcessRunStatus.FAILED.value, 3, "why\n")
