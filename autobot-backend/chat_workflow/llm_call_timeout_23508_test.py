# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A per-call LLM timeout is classified and messaged as a timeout, apart from the turn deadline (#23508)."""

from __future__ import annotations

import asyncio
import logging
from unittest.mock import AsyncMock

import pytest

from autobot_shared.bounded_queue import BoundedEventQueue
from chat_workflow import turn_control

pytestmark = pytest.mark.asyncio

CAP = 0.01


async def _events(monkeypatch, body, deadline: float = 30.0) -> list:
    monkeypatch.setattr(turn_control, "_drop_checkpoint", AsyncMock())
    monkeypatch.setattr(turn_control, "CHAT_TURN_TIMEOUT_SECONDS", deadline)
    monkeypatch.setattr(turn_control, "CHAT_LLM_CALL_TIMEOUT_SECONDS", CAP)
    queue = BoundedEventQueue(10, drop_namespace="queues", drop_reason="turn_progress_dropped_oldest")
    await turn_control._run_turn(body, queue, turn_control._Turn(session_id="s1"))
    return [queue.get_nowait() for _ in range(queue.qsize())]


async def _slow_stream_under_cap() -> None:
    """Stand-in for the streamed read: the cap fires as TimeoutError inside the capped block."""
    async with turn_control.llm_call_cap():
        async with asyncio.timeout(CAP):
            await asyncio.sleep(30)


async def test_a_stream_past_the_cap_is_a_classified_timeout(monkeypatch, caplog):
    async def body(_queue):
        await _slow_stream_under_cap()

    with caplog.at_level(logging.ERROR):
        events = await _events(monkeypatch, body)
    assert events[0] == {"type": "error", "content": turn_control.TIMEOUT_MESSAGE}
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "Chat LLM call timed out" in text
    assert "AUTOBOT_CHAT_LLM_CALL_TIMEOUT_SECONDS=0.01s" in text
    assert "Graph execution error" not in text


async def test_a_plain_inner_timeout_still_gets_the_generic_branch(monkeypatch, caplog):
    async def body(_queue):
        raise TimeoutError("Timeout on reading data from socket")

    with caplog.at_level(logging.ERROR):
        events = await _events(monkeypatch, body)
    assert events[0] == {"type": "error", "content": turn_control.ERROR_MESSAGE}
    assert "Graph execution error" in " ".join(r.getMessage() for r in caplog.records)


async def test_the_turn_deadline_inside_the_cap_is_not_converted(monkeypatch, caplog):
    async def body(_queue):
        async with turn_control.llm_call_cap():
            await asyncio.sleep(30)

    with caplog.at_level(logging.ERROR):
        events = await _events(monkeypatch, body, deadline=0.01)
    assert events[0] == {"type": "error", "content": turn_control.TIMEOUT_MESSAGE}
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "Chat turn timed out" in text
    assert "Chat LLM call timed out" not in text


async def test_a_cancellation_passes_through_the_cap():
    async def inner():
        async with turn_control.llm_call_cap():
            await asyncio.sleep(30)

    task = asyncio.ensure_future(inner())
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
