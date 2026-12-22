# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A per-call LLM timeout is classified and messaged as a timeout, apart from the turn deadline (#23508)."""

from __future__ import annotations

import asyncio
import logging
from unittest.mock import AsyncMock

import aiohttp
import pytest

from autobot_shared.bounded_queue import BoundedEventQueue
from autobot_shared.http_egress_guard import EGRESS_POLICY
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


class _Response:
    """An aiohttp-shaped response: async context manager whose body is a caller-supplied async iterator."""

    def __init__(self, chunks):
        self.content = chunks

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _Http:
    def __init__(self, response=None, post_error=None):
        self.response, self.post_error, self.timeout, self.guard_egress = response, post_error, None, None
        self.released = 0

    async def decrement_active(self):
        self.released += 1

    async def post(self, _url, json, timeout, guard_egress=None):  # noqa: A002
        self.timeout, self.guard_egress = timeout, guard_egress
        if self.post_error:
            raise self.post_error
        return self.response


async def _stalled_body():
    raise TimeoutError("Timeout on reading data from socket")
    yield b""  # pragma: no cover - makes this an async generator


async def _drain(http) -> None:
    async with turn_control.capped_llm_post(http, "http://llm", {}) as response:
        async for _ in response.content:
            pass


async def test_a_stalled_body_through_capped_llm_post_names_the_call_cap(monkeypatch):
    monkeypatch.setattr(turn_control, "CHAT_LLM_CALL_TIMEOUT_SECONDS", 7.0)
    http = _Http(_Response(_stalled_body()))
    with pytest.raises(turn_control.LlmCallTimeout) as err:
        await _drain(http)
    assert (err.value.env_name, err.value.cap_seconds) == ("AUTOBOT_CHAT_LLM_CALL_TIMEOUT_SECONDS", 7.0)
    assert http.timeout.total == 7.0


async def test_a_connect_timeout_names_the_connect_limit_not_the_call_cap():
    http = _Http(post_error=aiohttp.ConnectionTimeoutError("connect"))
    with pytest.raises(turn_control.LlmCallTimeout) as err:
        await _drain(http)
    assert err.value.env_name == turn_control.LLM_CONNECT_TIMEOUT_NAME
    assert err.value.cap_seconds == turn_control.TIMEOUT_HTTP_DEFAULT


async def test_a_connect_timeout_is_logged_with_its_own_limit(monkeypatch, caplog):
    async def body(_queue):
        await _drain(_Http(post_error=aiohttp.ConnectionTimeoutError("connect")))

    with caplog.at_level(logging.ERROR):
        events = await _events(monkeypatch, body)
    assert events[0] == {"type": "error", "content": turn_control.TIMEOUT_MESSAGE}
    text = " ".join(r.getMessage() for r in caplog.records)
    assert f"TIMEOUT_HTTP_DEFAULT={turn_control.TIMEOUT_HTTP_DEFAULT}s" in text


async def test_generator_close_passes_through_capped_llm_post():
    async def gen(http):
        async with turn_control.capped_llm_post(http, "http://llm", {}):
            yield 1
            await asyncio.sleep(30)

    agen = gen(_Http(_Response(None)))
    assert await agen.__anext__() == 1
    await agen.aclose()  # GeneratorExit must not be converted into LlmCallTimeout


async def test_cancelling_a_consumer_of_capped_llm_post_raises_cancelled():
    async def consume():
        async with turn_control.capped_llm_post(_Http(_Response(None)), "http://llm", {}):
            await asyncio.sleep(30)

    task = asyncio.ensure_future(consume())
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_the_llm_endpoint_is_posted_under_the_egress_policy():
    http = _Http(_Response(None))
    async with turn_control.capped_llm_post(http, "http://llm", {}):
        pass
    assert http.guard_egress is EGRESS_POLICY


async def test_the_slot_is_released_once_after_a_successful_post():
    http = _Http(_Response(None))
    async with turn_control.capped_llm_post(http, "http://llm", {}):
        assert http.released == 0
    assert http.released == 1


async def test_a_failed_post_releases_nothing_here_because_post_released_its_own():
    http = _Http(post_error=aiohttp.ClientConnectionError("down"))
    with pytest.raises(aiohttp.ClientConnectionError):
        await _drain(http)
    assert http.released == 0


async def test_the_slot_is_released_when_the_consumer_raises():
    http = _Http(_Response(None))
    with pytest.raises(ValueError):
        async with turn_control.capped_llm_post(http, "http://llm", {}):
            raise ValueError("consumer")
    assert http.released == 1
