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
    try:
        await _until_logged(row, "first")
        assert row.status == ProcessRunStatus.RUNNING.value
    finally:
        go_on.touch()
        await running
    logged = await asyncio.to_thread(Path(row.log_path).read_text, encoding="utf-8")
    assert logged == "first\nsecond\n"
    assert (row.status, row.exit_code, row.log_excerpt) == (ProcessRunStatus.COMPLETED.value, 0, "first\nsecond\n")


def _time_runs_out_once(row, text: str, monkeypatch) -> None:
    """The first wait of the run ends as a timeout as soon as *text* is in the log; later waits are real."""
    waits = []

    async def wait(tasks, timeout):
        waits.append(timeout)
        if len(waits) > 1:
            return await asyncio.wait(tasks, timeout=timeout)
        await _until_logged(row, text)
        return set(), tasks

    clock = SimpleNamespace(**{**vars(asyncio), "wait": wait})
    monkeypatch.setattr(process_adapter_service, "asyncio", clock)


async def _until_gone(pid: int) -> None:
    """Return once *pid* no longer runs; a zombie waiting for its parent no longer does."""

    def state() -> str:
        try:
            return Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rpartition(")")[2].split()[0]
        except (FileNotFoundError, ProcessLookupError):
            return "gone"

    async def look() -> None:
        while await asyncio.to_thread(state) not in ("Z", "X", "gone"):
            await asyncio.sleep(0.01)

    await asyncio.wait_for(look(), timeout=_WAIT_SECONDS)


@pytest.mark.asyncio
async def test_a_timeout_keeps_what_was_printed_and_stops_the_whole_group(run, monkeypatch) -> None:
    service, row = run
    row.args = ["-c", "sleep 600 & echo $! $$; wait"]
    _time_runs_out_once(row, "\n", monkeypatch)
    await service._run_process(uuid.uuid4(), "agent")
    pids, said = row.log_excerpt.splitlines()
    assert said == "timeout exceeded"
    assert (row.status, row.exit_code, row.signal) == (ProcessRunStatus.TIMED_OUT.value, None, "SIGKILL")
    for pid in pids.split():
        await _until_gone(int(pid))


@pytest.mark.asyncio
async def test_a_cancelled_run_leaves_no_process(run) -> None:
    service, row = run
    row.args = ["-c", "echo $$; exec sleep 600"]
    running = asyncio.ensure_future(service._run_process(uuid.uuid4(), "agent"))
    await _until_logged(row, "\n")
    pid = int(await asyncio.to_thread(Path(row.log_path).read_text, encoding="utf-8"))
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    await _until_gone(pid)


@pytest.mark.asyncio
async def test_a_command_that_opens_stderr_anew_does_not_empty_the_log(run) -> None:
    service, row = run
    row.args = ["-c", "echo result; echo warning >/dev/stderr"]
    await service._run_process(uuid.uuid4(), "agent")
    assert row.log_excerpt == "result\nwarning\n"


@pytest.mark.asyncio
async def test_a_log_that_is_gone_does_not_change_how_the_run_ended(run) -> None:
    service, row = run
    row.args = ["-c", 'rm "$0"/logs/processes/*.log', str(process_adapter_service.resolve_logs_dir().parent)]
    await service._run_process(uuid.uuid4(), "agent")
    assert (row.status, row.exit_code, row.log_excerpt) == (ProcessRunStatus.COMPLETED.value, 0, "")


def test_the_excerpt_ends_before_a_character_that_does_not_fit(tmp_path) -> None:
    log = tmp_path / "run.log"
    log.write_bytes(b"a" * (process_adapter_service._LOG_EXCERPT_MAX - 1) + "ž".encode("utf-8"))
    assert process_adapter_service._excerpt(log) == "a" * (process_adapter_service._LOG_EXCERPT_MAX - 1)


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
