# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tool calls run side by side only when that skips no check (#24407). The old import failed every batch."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from agent_loop.loop import AgentLoop
from agent_loop.types import AgentLoopConfig
from tools.parallel.executor import ParallelToolExecutor

READS = [
    {"tool_name": "list_directory", "args": {"path": "/a"}},
    {"tool_name": "grep_search", "args": {"path": "/b"}},
]


def _loop(**settings) -> tuple[AgentLoop, AsyncMock, AsyncMock]:
    """A loop with a recording executor dispatcher and a recording one-at-a-time dispatcher."""
    stream = MagicMock()
    stream.get_latest = AsyncMock(return_value=[])
    stream.publish = AsyncMock()
    side_by_side = AsyncMock(return_value={"ok": True})
    config = AgentLoopConfig(mandatory_think_enabled=False, think_on_completion=False, log_iterations=False, **settings)
    loop = AgentLoop(event_stream=stream, config=config, tool_executor=ParallelToolExecutor(side_by_side))
    one_at_a_time = AsyncMock(return_value={"status": "executed"})
    loop._dispatch_tool = one_at_a_time
    loop._run_verifier = AsyncMock(return_value=None)
    return loop, side_by_side, one_at_a_time


def test_running_side_by_side_is_off_until_chosen() -> None:
    assert AgentLoopConfig().enable_parallel_tools is False


@pytest.mark.asyncio
async def test_reads_run_side_by_side_and_are_answered_by_tool_name() -> None:
    loop, side_by_side, one_at_a_time = _loop(enable_parallel_tools=True)

    results = await loop._execute_tools(READS)

    assert sorted(results) == ["grep_search", "list_directory"]
    side_by_side.assert_any_await("list_directory", {"path": "/a"})
    side_by_side.assert_any_await("grep_search", {"path": "/b"})
    one_at_a_time.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("other", ["write_file", "bash", "a_tool_nobody_catalogued"])
async def test_a_batch_with_anything_but_reads_runs_one_at_a_time(other: str) -> None:
    loop, side_by_side, one_at_a_time = _loop(enable_parallel_tools=True, require_approval_for_sensitive=False)

    await loop._execute_tools([READS[0], {"tool_name": other, "args": {"path": "/c"}}])

    side_by_side.assert_not_awaited()
    assert one_at_a_time.await_count == 2


@pytest.mark.asyncio
async def test_a_denied_approval_runs_nothing() -> None:
    loop, side_by_side, one_at_a_time = _loop(enable_parallel_tools=True, require_approval_for_sensitive=True)
    loop._request_approval = AsyncMock(return_value=False)

    results = await loop._execute_tools([READS[0], {"tool_name": "bash", "args": {"cmd": "ls"}}])

    assert "denied" in results["bash"]["error"]
    side_by_side.assert_not_awaited()
    one_at_a_time.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_forbidden_tool_runs_nothing() -> None:
    loop, side_by_side, one_at_a_time = _loop(enable_parallel_tools=True, forbidden_tools=frozenset({"grep_search"}))

    results = await loop._execute_tools(READS)

    assert "forbidden" in results["grep_search"]["error"].lower()
    side_by_side.assert_not_awaited()
    one_at_a_time.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("side_by_side_chosen", [False, True])
@pytest.mark.parametrize(
    ("ids", "keys"),
    [
        (("c1", "c2"), ["grep_search#c1", "grep_search#c2"]),
        ((None, None), ["grep_search#1", "grep_search#2"]),
        (("c1", "c1"), ["grep_search#c1", "grep_search#c1.2"]),
    ],
)
async def test_two_calls_of_one_tool_keep_both_results(side_by_side_chosen: bool, ids, keys) -> None:
    loop, side_by_side, one_at_a_time = _loop(enable_parallel_tools=side_by_side_chosen)
    calls = [{"tool_name": "grep_search", "args": {"path": path}, "id": i} for path, i in zip(("/a", "/b"), ids)]
    side_by_side.side_effect = lambda name, args: {"read": args["path"]}
    one_at_a_time.side_effect = lambda tool: {"read": tool["args"]["path"]}

    results = await loop._execute_tools(calls)

    assert {key: result["read"] for key, result in results.items()} == dict(zip(keys, ("/a", "/b")))
