# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A live event published in one process reaches the clients of another (#24508).

Two real ``LiveEventManager`` instances stand for two processes. They share one fakeredis server, so
the numbering script, the replay stream and pub/sub are the real code paths.
"""

import asyncio
import logging
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock

import fakeredis
import pytest
from starlette.websockets import WebSocketState

import live_event_manager as manager_module
from api import live_events
from autobot_shared.eventually import eventually
from events import bus as bus_module
from events import channel_stream as stream_module
from events import live_relay as relay_module
from live_event_manager import LiveEventManager
from testkit.redis_standin import hand_out

CHANNEL = "task:t1"
CONTENT = "content-of-the-event"


class _Link:
    """One process's Redis client, whose subscription a test can cut."""

    def __init__(self, server):
        self.client = fakeredis.FakeAsyncRedis(server=server, decode_responses=True)
        self.down = False
        self.cut = asyncio.Event()

    async def connect(self):
        return None if self.down else self

    def __getattr__(self, name):
        return getattr(self.client, name)

    def pubsub(self):
        pubsub = self.client.pubsub()
        pubsub.listen = self._breakable(pubsub.listen)
        return pubsub

    def _breakable(self, listen):
        async def frames():
            source = listen()
            while True:
                frame, cut = asyncio.ensure_future(anext(source)), asyncio.ensure_future(self.cut.wait())
                try:
                    done, _pending = await asyncio.wait({frame, cut}, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for waiting in (frame, cut):
                        if not waiting.done():
                            waiting.cancel()
                if cut in done:
                    self.cut.clear()
                    raise ConnectionError("cut")
                yield frame.result()

        return frames


def _ws(send_json=None):
    ws = MagicMock()
    ws.client_state = WebSocketState.CONNECTED
    ws.frames = []
    ws.send_json = send_json or AsyncMock(side_effect=ws.frames.append)
    ws.close = AsyncMock()
    return ws


def _numbers(ws):
    return [f["event_id"] for f in ws.frames if f["type"] == "live_event"]


@pytest.fixture
def server(monkeypatch):
    server = fakeredis.FakeServer()
    hand_out(monkeypatch, fakeredis.FakeAsyncRedis(server=server, decode_responses=True), stream_module)
    stream = stream_module.ChannelEventStream()
    for module in (manager_module, live_events):
        monkeypatch.setattr(module, "get_channel_event_stream", lambda: stream)
    monkeypatch.setattr(relay_module, "LIVE_RELAY_RETRY_SECONDS", 0.01)
    return server


def _process(server):
    manager, link = LiveEventManager(), _Link(server)
    manager.relay.redis = link.connect
    return manager, link


@asynccontextmanager
async def _processes(server, count=2):
    built = [_process(server) for _ in range(count)]
    try:
        for manager, _link in built:
            manager.relay.start()
        await eventually(lambda: all(manager.relay.listening for manager, _link in built))
        yield built
    finally:
        for manager, _link in built:
            await manager.shutdown()


async def test_an_event_reaches_both_processes_once(server):
    async with _processes(server) as [(a, _), (b, _)]:
        on_a, on_b = _ws(), _ws()
        await a.subscribe(on_a, CHANNEL)
        await b.subscribe(on_b, CHANNEL)
        await a.publish(CHANNEL, "step", {"n": 1})
        await a.publish(CHANNEL, "step", {"n": 2})
        await eventually(lambda: len(on_a.frames) >= 2 and len(on_b.frames) >= 2)
        assert [f["payload"] for f in on_b.frames] == [{"n": 1}, {"n": 2}]
        assert _numbers(on_a) == _numbers(on_b) == [1, 2]


async def test_events_of_two_publishers_arrive_in_number_order(server):
    async with _processes(server) as [(a, _), (b, _)]:
        on_a, on_b = _ws(), _ws()
        await a.subscribe(on_a, CHANNEL)
        await b.subscribe(on_b, CHANNEL)
        await asyncio.gather(*(process.publish(CHANNEL, "step", {}) for _ in range(10) for process in (a, b)))
        await eventually(lambda: len(on_a.frames) >= 20 and len(on_b.frames) >= 20)
        assert _numbers(on_a) == _numbers(on_b) == list(range(1, 21))


async def test_a_process_that_never_listens_still_reaches_the_others(server):
    """A task worker publishes and has no clients of its own."""
    async with _processes(server, count=1) as [(web, _)]:
        client = _ws()
        await web.subscribe(client, CHANNEL)
        worker, _link = _process(server)
        assert await worker.publish(CHANNEL, "step", {}) == 0
        await eventually(lambda: _numbers(client) == [1])


async def test_without_redis_the_own_process_is_still_served(server):
    async with _processes(server, count=1) as [(a, link)]:
        client = _ws()
        await a.subscribe(client, CHANNEL)
        link.down = True
        assert await a.publish(CHANNEL, "step", {}) == 1
        await eventually(lambda: len(client.frames) == 1)


async def test_a_lost_listener_comes_back_says_so_once_and_asks_for_a_resync(server, caplog):
    async with _processes(server) as [(a, _), (b, link)]:
        client = _ws()
        await b.subscribe(client, CHANNEL)
        with caplog.at_level(logging.WARNING, logger=relay_module.logger.name):
            link.down = True
            link.cut.set()
            await eventually(lambda: not b.relay.listening)
            await b.publish(CHANNEL, "own", {})  # served directly while the listener is away
            await a.publish(CHANNEL, "missed", {})
            link.down = False
            await eventually(lambda: b.relay.listening and any(f["type"] == "resync" for f in client.frames))
        await a.publish(CHANNEL, "after", {})
        await eventually(lambda: any(f.get("event_type") == "after" for f in client.frames))
        assert [f.get("event_type", f["type"]) for f in client.frames] == ["own", "resync", "after"]
        said = [r.getMessage() for r in caplog.records]
        assert sum("are not received" in line for line in said) == 1
        assert sum("received again" in line for line in said) == 1


async def test_a_client_that_stops_reading_does_not_hold_up_the_listener(server):
    async def never(_message):
        await asyncio.Event().wait()

    async with _processes(server) as [(a, _), (b, _)]:
        stalled, healthy = _ws(never), _ws()
        await b.subscribe(stalled, CHANNEL)
        await b.subscribe(healthy, CHANNEL)
        for _ in range(3):
            await a.publish(CHANNEL, "step", {})
        await eventually(lambda: _numbers(healthy) == [1, 2, 3])


async def test_a_resume_on_another_process_has_no_gap_and_no_double(server, monkeypatch):
    async with _processes(server) as [(a, _), (b, _)]:
        monkeypatch.setattr(bus_module, "get_live_event_manager", lambda: b)
        for _ in range(3):
            await a.publish(CHANNEL, "step", {}, durable=True)
        client = _ws()

        async def send(frame):
            client.frames.append(frame)
            if frame.get("event_id") == 2:  # an event published while the replay is being sent
                await a.publish(CHANNEL, "step", {}, durable=True)
                await eventually(lambda: b._resume._held.get((id(client), CHANNEL)))

        client.send_json = send
        await live_events._handle_subscribe(client, CHANNEL, None, last_event_id=1)
        await a.publish(CHANNEL, "step", {}, durable=True)
        await eventually(lambda: 5 in _numbers(client))
        assert _numbers(client) == [2, 3, 4, 5]


async def test_a_relayed_copy_arriving_after_the_replay_is_skipped(server):
    manager, _link = _process(server)
    client = _ws()
    replayed = {"type": "live_event", "channel": CHANNEL, "event_type": "step", "event_id": 5, "payload": {}}
    manager.hold(client, CHANNEL)
    await manager.subscribe(client, CHANNEL)
    manager.release(client, CHANNEL, 4, [replayed])
    for number in (4, 5, 6):
        await manager._deliver_relayed({**replayed, "event_id": number})
    await manager.drain()
    assert _numbers(client) == [6]
    await manager.shutdown()


async def test_a_lost_sequence_does_not_silence_a_resumed_client(server):
    """Redis lost its counter: a client that says 50 must still get the new events 1, 2, ..."""
    result = await stream_module.ChannelEventStream().replay_since(CHANNEL, 50)
    assert (result.resync_required, result.floor) == (False, 0)


async def test_nothing_of_an_events_content_is_logged(server, caplog):
    manager, _link = _process(server)
    with caplog.at_level(logging.DEBUG):
        await manager.relay._receive('{"kind": "event", "origin": "x", "direct": false}\n{"payload": "' + CONTENT)
    assert "could not be delivered" in caplog.text
    assert CONTENT not in caplog.text
