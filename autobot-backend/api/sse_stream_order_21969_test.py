# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Frame order and cleanup of the A2A task-event and OpenAI-compatible streams (#21969)."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from api import a2a as a2a_mod
from api import openai_compat as compat_mod
from autobot_shared import redis_client
from autobot_shared.testkit.fake_pubsub import QueuePubSub


class _PubSub(QueuePubSub):
    """Plays *messages*, then stays silent like a live subscription."""

    def __init__(self, messages):
        super().__init__()
        self.subscribe = AsyncMock(side_effect=super().subscribe)
        self.unsubscribe, self.close = AsyncMock(), AsyncMock()
        for data in messages:
            self.put(data)


def _a2a_stream(monkeypatch, *messages, state="working", known=True):
    pubsub = _PubSub(list(messages))
    redis = SimpleNamespace(pubsub=lambda: pubsub)
    monkeypatch.setattr(redis_client, "get_async_redis_client", AsyncMock(return_value=redis))
    task = SimpleNamespace(status=SimpleNamespace(state=SimpleNamespace(value=state))) if known else None
    manager = SimpleNamespace(get_task=lambda _task_id: task)
    return a2a_mod._task_event_generator("t1", manager), pubsub


def _frame(event):
    return f"data: {event}\n\n"


def _closed(pubsub):
    pubsub.unsubscribe.assert_awaited_once_with("a2a:events:t1")
    pubsub.close.assert_awaited_once_with()


async def _drain(stream):
    return await asyncio.wait_for(_collect(stream), 5)


async def _collect(stream):
    return [frame async for frame in stream]


@pytest.mark.asyncio
@pytest.mark.parametrize("end", ["completed", "failed", "cancelled"])
async def test_a_published_end_state_is_the_last_frame(monkeypatch, end):
    terminal = json.dumps({"event": "state_change", "state": end, "terminal": True})
    stream, pubsub = _a2a_stream(monkeypatch, terminal)

    frames = await _drain(stream)

    first = json.dumps({"event": "state_change", "state": "working", "task_id": "t1"})
    assert frames == [_frame(first), _frame(terminal)]
    _closed(pubsub)


@pytest.mark.asyncio
@pytest.mark.parametrize("end", ["completed", "failed", "cancelled"])
async def test_a_task_already_ended_sends_its_state_only(monkeypatch, end):
    stream, pubsub = _a2a_stream(monkeypatch, state=end)

    frames = await _drain(stream)

    assert frames == [_frame(json.dumps({"event": "state_change", "state": end, "task_id": "t1"}))]
    _closed(pubsub)


@pytest.mark.asyncio
async def test_an_expired_task_sends_an_error_and_closes(monkeypatch):
    stream, pubsub = _a2a_stream(monkeypatch, known=False)

    assert await _drain(stream) == [_frame('{"event":"error","message":"Task expired"}')]
    _closed(pubsub)


@pytest.mark.asyncio
async def test_silence_for_fifteen_seconds_sends_a_heartbeat(monkeypatch):
    real_wait_for, waited = asyncio.wait_for, []

    async def first_wait_times_out(awaitable, timeout):
        waited.append(timeout)
        if len(waited) == 1:
            awaitable.close()
            raise asyncio.TimeoutError
        return await real_wait_for(awaitable, timeout)

    stream, _pubsub = _a2a_stream(monkeypatch)
    await anext(stream)
    monkeypatch.setattr(a2a_mod.asyncio, "wait_for", first_wait_times_out)

    assert await anext(stream) == ": heartbeat\n\n"
    assert waited == [15.0]
    await stream.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("frames_read", [1, 2])
async def test_closing_the_stream_early_closes_the_subscription(monkeypatch, frames_read):
    stream, pubsub = _a2a_stream(monkeypatch, json.dumps({"event": "artifact_added"}))
    for _ in range(frames_read):
        await asyncio.wait_for(anext(stream), 5)
    pubsub.close.assert_not_awaited()

    await stream.aclose()

    _closed(pubsub)


@pytest.fixture
def writes(monkeypatch):
    """Both spend writes, recording their order; the price is fixed."""
    log: list = []
    key_spend = AsyncMock(side_effect=lambda *a: log.append("key"))
    usage = AsyncMock(side_effect=lambda **kw: log.append("usage"))
    monkeypatch.setattr(compat_mod, "_record_key_spend", key_spend)
    monkeypatch.setattr(compat_mod, "record_token_usage", usage)
    tracker = MagicMock()
    tracker.calculate_cost.return_value = 0.5
    monkeypatch.setattr(compat_mod, "get_cost_tracker", lambda: tracker)
    return log


def _completion(include_usage=False):
    async def stream_completion(_request):
        for chunk in ("Hel", "", "lo"):
            yield chunk

    provider = SimpleNamespace(provider_name="p", stream_completion=stream_completion)
    return compat_mod._stream_generator(provider, object(), "id-1", "m", include_usage=include_usage)


def _shape(line):
    """``role``, ``content:<text>``, the finish reason, ``usage`` / ``cost`` or ``done``."""
    if line == "data: [DONE]\n\n":
        return "done"
    chunk = json.loads(line.removeprefix("data: "))
    if not chunk["choices"]:
        return "usage" if chunk["usage"].get("total_tokens") else "cost"
    choice = chunk["choices"][0]
    if choice["delta"].get("content"):
        return f"content:{choice['delta']['content']}"
    return choice["finish_reason"] or "role"


@pytest.mark.asyncio
@pytest.mark.parametrize("include_usage,tail", [(False, "cost"), (True, "usage")])
async def test_the_chunks_come_in_order_and_spend_is_recorded_once_after_done(writes, include_usage, tail):
    shapes, writes_at_done = [], None
    async for line in _completion(include_usage):
        shapes.append(_shape(line))
        if shapes[-1] == "done":
            writes_at_done = list(writes)

    assert shapes == ["role", "content:Hel", "content:lo", "stop", tail, "done"]
    assert writes_at_done == [] and writes == ["key", "usage"]


@pytest.mark.asyncio
@pytest.mark.parametrize("last_read", ["content:Hel", "done"])
async def test_a_cancelled_stream_records_no_spend(writes, last_read):
    stream = _completion()
    while _shape(await anext(stream)) != last_read:
        pass

    await stream.aclose()

    assert writes == []
