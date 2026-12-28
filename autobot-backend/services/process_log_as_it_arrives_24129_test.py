# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The output of a process is in its log while it runs, and a timeout keeps it (#24129).

Real child processes; only the database is stood in, by one row.
"""

from __future__ import annotations

import asyncio
import threading
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from models.process_run import ProcessRunStatus
from services import process_adapter_service
from services.process_adapter_service import ProcessAdapterService

_WAIT_SECONDS = 30
_ROW_TIMEOUT = 20 * _WAIT_SECONDS  # never the reason why a test ends


@pytest.fixture
def run(tmp_path, monkeypatch):
    """(service, row) for one queued run whose log goes to a directory of the test."""
    monkeypatch.setattr(process_adapter_service, "resolve_logs_dir", lambda: tmp_path / "logs")
    row = SimpleNamespace(
        status=ProcessRunStatus.QUEUED.value, command="sh", args=[], timeout_seconds=_ROW_TIMEOUT, log_path=None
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


def _time_runs_out_once(row, text: str, monkeypatch) -> list:
    """The first wait of the run ends as a timeout as soon as *text* is in the log; later waits are real.

    Returns the timeouts the run asked for.
    """
    waits: list = []

    async def wait(tasks, timeout=None):
        waits.append(timeout)
        if len(waits) > 1:
            return await asyncio.wait(tasks, timeout=timeout)
        await _until_logged(row, text)
        return set(), tasks

    clock = SimpleNamespace(**{**vars(asyncio), "wait": wait})
    monkeypatch.setattr(process_adapter_service, "asyncio", clock)
    return waits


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
    waits = _time_runs_out_once(row, "\n", monkeypatch)
    await service._run_process(uuid.uuid4(), "agent")
    assert waits[0] == _ROW_TIMEOUT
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
    assert (row.status, row.log_excerpt) == (ProcessRunStatus.CANCELLED.value, "Stopped before it ended")
    assert service._running_counts["agent"] == 0


async def _until_the_command_ended(service: ProcessAdapterService, run_id: str) -> None:
    while service._processes[run_id].returncode is None:
        await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_a_signal_reaches_what_the_command_left_in_the_background(run) -> None:
    """The command has ended, and its child still holds the output: the run goes on and can be stopped."""
    service, row = run
    row.args = ["-c", "sleep 600 & echo $!"]
    run_id = uuid.uuid4()
    running = asyncio.ensure_future(service._run_process(run_id, "agent"))
    await _until_logged(row, "\n")
    pid = int(await asyncio.to_thread(Path(row.log_path).read_text, encoding="utf-8"))
    await asyncio.wait_for(_until_the_command_ended(service, str(run_id)), timeout=_WAIT_SECONDS)
    assert await service.signal_process(str(run_id), "SIGTERM")
    await asyncio.wait_for(running, timeout=_WAIT_SECONDS)
    await _until_gone(pid)
    assert not await service.signal_process(str(run_id), "SIGTERM")


@pytest.mark.parametrize("group", [1, 0, -1])
def test_a_signal_never_goes_to_every_process(group: int, monkeypatch) -> None:
    sent = MagicMock()
    monkeypatch.setattr(process_adapter_service.os, "killpg", sent)
    assert not process_adapter_service._signal_group(group, 15)
    sent.assert_not_called()


@pytest.mark.asyncio
async def test_a_stopped_copy_waits_for_the_write_it_began(monkeypatch) -> None:
    begun, go_on, written = threading.Event(), threading.Event(), []

    def slow_write(_log, part: bytes) -> None:
        begun.set()
        go_on.wait(_WAIT_SECONDS)
        written.append(part)

    monkeypatch.setattr(process_adapter_service, "_write_now", slow_write)
    proc = SimpleNamespace(stdout=SimpleNamespace(read=AsyncMock(return_value=b"part")))
    copying = asyncio.ensure_future(process_adapter_service._copy_output(proc, None))
    assert await asyncio.to_thread(begun.wait, _WAIT_SECONDS)
    ending = asyncio.ensure_future(process_adapter_service._end_copy(copying, uuid.uuid4()))
    for _ in range(20):  # the loop comes round often enough for a copy that does not wait to be over
        await asyncio.sleep(0)
    assert not ending.done()
    go_on.set()
    await ending
    assert written == [b"part"] and copying.cancelled()


@pytest.mark.asyncio
async def test_a_log_that_cannot_be_written_stops_the_whole_run(run, monkeypatch) -> None:
    service, row = run
    pids = []

    def full_disk(_log, part: bytes) -> None:
        pids.append(int(part))
        raise OSError("no space left")

    monkeypatch.setattr(process_adapter_service, "_write_now", full_disk)
    row.args = ["-c", "sleep 600 & echo $!"]
    await service._run_process(uuid.uuid4(), "agent")
    assert row.status == ProcessRunStatus.FAILED.value
    await _until_gone(pids[0])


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


def test_a_nul_does_not_reach_the_database(tmp_path) -> None:
    log = tmp_path / "run.log"
    log.write_bytes(b"ok\0\n")
    assert process_adapter_service._excerpt(log) == "ok\N{REPLACEMENT CHARACTER}\n"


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
async def test_a_run_without_a_place_for_its_log_fails_and_gives_its_slot_back(run, monkeypatch) -> None:
    service, row = run
    monkeypatch.setattr(process_adapter_service, "resolve_logs_dir", MagicMock(side_effect=RuntimeError("no home")))
    service._running_counts["agent"] = 1
    await service._run_process(uuid.uuid4(), "agent")
    assert (row.status, row.log_excerpt) == (ProcessRunStatus.FAILED.value, "Internal process runner error")
    assert service._running_counts["agent"] == 0


@pytest.mark.asyncio
async def test_a_failing_process_keeps_its_exit_code_and_output(run) -> None:
    service, row = run
    row.args = ["-c", "echo why >&2; exit 3"]
    await service._run_process(uuid.uuid4(), "agent")
    assert (row.status, row.exit_code, row.log_excerpt) == (ProcessRunStatus.FAILED.value, 3, "why\n")
