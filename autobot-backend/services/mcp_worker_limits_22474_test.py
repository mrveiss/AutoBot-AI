# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A worker's process limit, its CPU allowance, and calls whose outcome is not known (#22474).

Nothing here depends on how many threads the user running the tests has: the process table is a folder, and
``setrlimit`` is replaced.
"""

import asyncio
import os
import resource
from unittest.mock import AsyncMock, patch

import pytest

from services.mcp_admin_access import recorded_call
from services.mcp_isolated_runtime import IsolatedBridgeClient
from services.mcp_isolation_config import apply_rlimits, policy_for, renew_cpu_allowance, worker_nproc_limit


def _process(proc_root, pid: int, uid: int, threads: int) -> None:
    (proc_root / str(pid)).mkdir()
    status = f"Name:\tx\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\nThreads:\t{threads}\n"
    (proc_root / str(pid) / "status").write_text(status, encoding="utf-8")


def test_the_worker_limit_is_what_the_user_runs_plus_the_headroom(tmp_path) -> None:
    _process(tmp_path, 1, os.getuid(), 500)
    _process(tmp_path, 2, os.getuid(), 31)
    _process(tmp_path, 3, os.getuid() + 1, 900)  # another user's: not counted
    (tmp_path / "4").mkdir()  # ended while being read
    (tmp_path / "self").mkdir()

    assert worker_nproc_limit(256, str(tmp_path)) == 787


def test_no_limit_is_guessed_when_the_processes_cannot_be_counted(tmp_path) -> None:
    assert worker_nproc_limit(256, str(tmp_path / "missing")) == 0
    with patch("resource.setrlimit") as setrlimit:
        apply_rlimits(cpu_seconds=0, memory_mb=0, nofile=0, nproc=0)
    setrlimit.assert_not_called()


def test_the_cpu_allowance_starts_from_what_the_process_has_used() -> None:
    usage = type("Usage", (), {"ru_utime": 100.0, "ru_stime": 20.5})()
    infinity = resource.RLIM_INFINITY
    with patch("resource.getrusage", return_value=usage), patch("resource.setrlimit") as setrlimit:
        with patch("resource.getrlimit", return_value=(infinity, infinity)):
            renew_cpu_allowance(30)
    setrlimit.assert_called_once_with(resource.RLIMIT_CPU, (151, infinity))


@pytest.mark.asyncio
async def test_a_call_that_may_have_run_is_recorded_as_unknown() -> None:
    lost = {"success": False, "result": "no answer", "may_have_run": True}
    with patch("services.mcp_admin_access.record_admin_tool", AsyncMock(return_value=True)) as recorded:
        await recorded_call("user", "write_file", "filesystem_mcp", None, AsyncMock(return_value=lost))

    assert [call.args[3] for call in recorded.await_args_list] == ["admitted", "unknown"]


@pytest.mark.asyncio
async def test_a_worker_that_does_not_answer_says_the_call_may_have_run() -> None:
    client = IsolatedBridgeClient("filesystem_mcp", policy_for("filesystem_mcp"))
    with patch.object(client, "_ensure_alive", AsyncMock()):
        with patch.object(client, "_raw_request", AsyncMock(side_effect=asyncio.TimeoutError())):
            result = await client.call_tool("write_file", {})

    assert result["success"] is False and result["may_have_run"] is True


@pytest.mark.asyncio
async def test_a_fresh_worker_gets_time_to_start_once() -> None:
    client = IsolatedBridgeClient("filesystem_mcp", policy_for("filesystem_mcp"))
    client._fresh = True
    with patch.object(client, "_raw_request", AsyncMock(return_value={"result": 1})) as request:
        await client._exchange({"method": "ping"}, 2.0)
        await client._exchange({"method": "ping"}, 2.0)

    first, second = (call.kwargs["timeout"] for call in request.await_args_list)
    assert first > 2.0 and second == 2.0


@pytest.mark.asyncio
async def test_faults_outside_the_window_no_longer_keep_a_bridge_off() -> None:
    client = IsolatedBridgeClient("filesystem_mcp", policy_for("filesystem_mcp"))
    client._permanently_failed, client._restart_count, client._last_fault_ts = True, 6, float("-inf")
    with patch.object(client, "start", AsyncMock()) as start:
        await client._ensure_alive()

    start.assert_awaited_once()
    assert client._restart_count == 0 and not client._permanently_failed
