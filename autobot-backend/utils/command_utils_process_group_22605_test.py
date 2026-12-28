# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""A streamed command that is cancelled, or whose consumer stops early, is stopped with its whole process group."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from utils import command_utils


@pytest.fixture
def started(monkeypatch):
    """A shell that never finishes streaming; records how it was started and how it was stopped."""
    process = SimpleNamespace(returncode=None, pid=4242)
    spawn = AsyncMock(return_value=process)
    reap = AsyncMock()

    async def _never_ending(queue, done):
        yield command_utils.CmdOutputChunk(content="tick", chunk_type="stdout")
        await asyncio.Event().wait()

    monkeypatch.setattr(command_utils.asyncio, "create_subprocess_shell", spawn)
    monkeypatch.setattr(command_utils, "_setup_stream_tasks", AsyncMock(return_value=MagicMock()))
    monkeypatch.setattr(command_utils, "_yield_chunks_from_queue", _never_ending)
    monkeypatch.setattr(command_utils, "kill_and_reap", reap)
    return SimpleNamespace(process=process, spawn=spawn, reap=reap)


async def _first_chunk_then(stop: str) -> None:
    stream = command_utils.execute_shell_command_streaming("sleep 600 & wait")
    await stream.__anext__()
    if stop == "close":
        await stream.aclose()
        return
    task = asyncio.ensure_future(stream.__anext__())
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["cancel", "close"])
async def test_the_shell_leads_its_own_group_and_the_group_is_stopped(started, stop) -> None:
    await _first_chunk_then(stop)

    assert started.spawn.await_args.kwargs["start_new_session"] is True
    started.reap.assert_awaited_once_with(started.process, bounded=True, process_group=True)


@pytest.mark.asyncio
async def test_a_shell_that_exited_while_its_child_still_streams_is_stopped_with_its_group(started) -> None:
    """asyncio sets returncode when the shell exits, while a backgrounded child still holds the pipes."""
    started.process.returncode = 0
    await _first_chunk_then("close")
    started.reap.assert_awaited_once_with(started.process, bounded=True, process_group=True)


@pytest.mark.asyncio
async def test_a_consumer_that_stops_after_the_final_chunk_signals_nothing(monkeypatch, started) -> None:
    async def _one_chunk(queue, done):
        yield command_utils.CmdOutputChunk(content="tick", chunk_type="stdout")

    monkeypatch.setattr(command_utils, "_yield_chunks_from_queue", _one_chunk)
    started.process.wait = AsyncMock(return_value=0)
    started.process.returncode = 0
    monkeypatch.setattr(command_utils, "_setup_stream_tasks", AsyncMock(return_value=asyncio.sleep(0)))
    stream = command_utils.execute_shell_command_streaming("echo tick")
    chunks = [await stream.__anext__(), await stream.__anext__()]  # the output, then the final chunk
    await stream.aclose()

    assert chunks[-1].is_final
    started.reap.assert_not_awaited()
