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
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import fakeredis
import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import NoPermissionError, OutOfMemoryError, ReadOnlyError, ResponseError
from redis.exceptions import TimeoutError as RedisTimeoutError
from starlette.websockets import WebSocketState

import live_event_manager as manager_module
from api import live_events
from autobot_shared.eventually import eventually
from events import bus as bus_module
from events import channel_stream as stream_module
from events import live_relay as relay_module
from events.client_sender import CLIENT_QUEUE_MAX
from live_event_manager import LiveEventManager
from testkit.redis_standin import hand_out

CHANNEL = "task:t1"
CONTENT = "content-of-the-event"


class _Link:
    """One process's Redis client, whose subscription and scripts a test can break."""

    def __init__(self, server):
        self.client = fakeredis.FakeAsyncRedis(server=server, decode_responses=True)
        self.down = False
        self.cut = asyncio.Event()
        self.mute = False  # half open: the connection raises nothing and delivers nothing
        self.delivering = asyncio.Event()  # cleared: what arrives waits here
        self.delivering.set()
        self.script_error = None  # raised by the next script
        self.script_runs = 1  # how often the next script runs before it answers or fails
        self.before_error = None  # awaited between the next script's run and its failure

    async def eval(self, *args):
        error, runs, self.script_error, self.script_runs = self.script_error, self.script_runs, None, 1
        before, self.before_error = self.before_error, None
        result = None
        for _ in range(runs):
            result = await self.client.eval(*args)
        if before is not None:
            await before()
        if error is not None:
            raise error
        return result

    async def connect(self):
        return None if self.down else self

    def __getattr__(self, name):
        return getattr(self.client, name)

    def pubsub(self):
        pubsub = self.client.pubsub()
        pubsub.get_message = self._breakable(pubsub.get_message)
        return pubsub

    def _breakable(self, get_message):
        async def one(*args, **kwargs):
            frame = asyncio.ensure_future(get_message(*args, **kwargs))
            cut = asyncio.ensure_future(self.cut.wait())
            try:
                done, _pending = await asyncio.wait({frame, cut}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for waiting in (frame, cut):
                    if not waiting.done():
                        waiting.cancel()
            if cut in done:
                self.cut.clear()
                raise ConnectionError("cut")
            await self.delivering.wait()
            return None if self.mute else frame.result()

        return one


def _ws(send_json=None):
    ws = MagicMock()
    ws.client_state = WebSocketState.CONNECTED
    ws.frames = []
    ws.send_json = send_json or AsyncMock(side_effect=ws.frames.append)
    ws.close = AsyncMock()
    return ws


def _numbers(ws):
    return [f.get("event_id") for f in ws.frames if f["type"] == "live_event"]


@pytest.fixture
def server(monkeypatch):
    server = fakeredis.FakeServer()
    hand_out(monkeypatch, fakeredis.FakeAsyncRedis(server=server, decode_responses=True), stream_module)
    stream = stream_module.ChannelEventStream()
    for module in (manager_module, live_events):
        monkeypatch.setattr(module, "get_channel_event_stream", lambda: stream)
    monkeypatch.setattr(relay_module, "LIVE_RELAY_RETRY_SECONDS", 0.01)
    monkeypatch.setattr(relay_module, "LIVE_RELAY_RETRY_MAX_SECONDS", 0.04)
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


async def test_a_last_event_published_by_the_shutdown_reaches_the_own_clients(server):
    async with _processes(server, count=1) as [(a, _)]:
        await a.subscribe(client := _ws(), CHANNEL)
        a.at_shutdown("last-words", lambda: a.publish(CHANNEL, "step", {}))
        await a.shutdown()
        assert _numbers(client) == [1]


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


def _kinds(ws):
    return [f["type"] for f in ws.frames]


@asynccontextmanager
async def _watched(server):
    """Two linked processes, each with one client of the channel."""
    async with _processes(server) as [(a, link), (b, _)]:
        on_a, on_b = _ws(), _ws()
        await a.subscribe(on_a, CHANNEL)
        await b.subscribe(on_b, CHANNEL)
        yield a, link, on_a, on_b


async def _recorded(link):
    return await link.client.xlen(stream_module.ChannelEventStream.keys(CHANNEL)[1])


async def test_a_refused_script_delivers_here_once_and_tells_the_others_to_resync(server):
    async with _watched(server) as (a, link, on_a, on_b):
        link.script_error, link.script_runs = ResponseError("NOPERM"), 0

        await a.publish(CHANNEL, "step", {}, durable=True)
        await eventually(lambda: "resync" in _kinds(on_b))
        await a.drain()

        assert _kinds(on_a) == ["live_event"]
        assert _kinds(on_b) == ["resync"]
        assert await _recorded(link) == 1


@pytest.mark.parametrize("listener_first", [False, True])
async def test_a_script_that_ran_without_answering_delivers_here_once(server, listener_first):
    async with _watched(server) as (a, link, on_a, on_b):
        link.script_error = RedisTimeoutError("answer lost")
        if listener_first:
            link.before_error = lambda: eventually(lambda: on_a.frames)
        else:
            link.delivering.clear()

        await a.publish(CHANNEL, "step", {}, durable=True)
        link.delivering.set()
        await eventually(lambda: on_a.frames and _numbers(on_b) and "resync" in _kinds(on_b))
        await a.publish(CHANNEL, "step", {}, durable=True)  # by its arrival the first copy has passed
        await eventually(lambda: 3 in _numbers(on_a) and 3 in _numbers(on_b))

        assert _numbers(on_a) == ([1, 3] if listener_first else [None, 3])
        assert _kinds(on_a) == ["live_event", "live_event"]
        assert _numbers(on_b) == [1, 3]
        assert await _recorded(link) == 2
        assert (await stream_module.ChannelEventStream().replay_since(CHANNEL, 1)).resync_required


async def test_a_refused_connection_serves_the_own_clients_at_once(server):
    async with _watched(server) as (a, link, on_a, on_b):
        await a.publish(CHANNEL, "step", {}, durable=True)
        await eventually(lambda: on_a.frames and on_b.frames)
        link.script_error, link.script_runs = RedisConnectionError("refused"), 0

        assert await a.publish(CHANNEL, "step", {}, durable=True) == 1
        await eventually(lambda: len(on_a.frames) == 2 and "resync" in _kinds(on_b))

        assert _kinds(on_a) == ["live_event", "live_event"]
        assert _numbers(on_a) == [1, None]
        assert _numbers(on_b) == [1]
        assert (await stream_module.ChannelEventStream().replay_since(CHANNEL, 1)).resync_required


async def test_a_refused_publish_delivers_here_once_under_the_recorded_number(server, monkeypatch):
    script = relay_module._NUMBER_RECORD_AND_PUBLISH
    refused = script.replace("'PUBLISH', ARGV[2], ", "'PUBLISH', ")  # one argument short: Redis refuses it
    assert refused != script
    monkeypatch.setattr(relay_module, "_NUMBER_RECORD_AND_PUBLISH", refused)
    async with _watched(server) as (a, link, on_a, on_b):
        assert await a.publish(CHANNEL, "step", {}, durable=True) == 1
        await eventually(lambda: on_a.frames)

        assert _numbers(on_a) == [1]
        assert on_b.frames == []
        assert await _recorded(link) == 1


async def test_a_script_the_client_library_sends_twice_counts_once(server):
    async with _watched(server) as (a, link, on_a, on_b):
        link.script_runs = 2

        await a.publish(CHANNEL, "step", {}, durable=True)
        await a.publish(CHANNEL, "step", {}, durable=True)
        await eventually(lambda: 2 in _numbers(on_a) and 2 in _numbers(on_b))

        assert (_numbers(on_a), _numbers(on_b)) == ([1, 2], [1, 2])
        assert await _recorded(link) == 2


async def test_an_event_that_cannot_be_recorded_is_delivered_and_breaks_the_replay(server):
    async with _watched(server) as (a, link, _on_a, on_b):
        _sequence, stream, broken = stream_module.ChannelEventStream.keys(CHANNEL)
        await link.client.set(stream, "not a stream")

        await a.publish(CHANNEL, "step", {}, durable=True)
        await eventually(lambda: _numbers(on_b) == [1])

        assert await link.client.get(broken) == "1"


async def test_a_subscription_that_stops_answering_is_replaced(server, monkeypatch):
    monkeypatch.setattr(relay_module, "LIVE_RELAY_PING_SECONDS", 0.02)
    monkeypatch.setattr(relay_module, "LIVE_RELAY_PING_WAIT_SECONDS", 0.5)
    async with _processes(server, count=1) as [(b, link)]:
        client = _ws()
        await b.subscribe(client, CHANNEL)
        link.mute = True

        await eventually(lambda: not b.relay.listening)
        link.mute = False
        await eventually(lambda: b.relay.listening and "resync" in _kinds(client))


async def test_work_registered_for_the_ping_runs_again_and_again(server, monkeypatch):
    monkeypatch.setattr(relay_module, "LIVE_RELAY_PING_SECONDS", 0.01)
    runs = []

    async def work():
        runs.append(True)

    async with _processes(server, count=1) as [(a, _)]:
        a.relay.every_ping("work", work)
        await eventually(lambda: len(runs) >= 2)


async def test_the_wait_between_attempts_doubles_up_to_the_maximum(server):
    async with _processes(server, count=1) as [(b, link)]:
        link.down = True
        link.cut.set()
        await eventually(lambda: b.relay._delay == 0.04)

        link.down = False
        await eventually(lambda: b.relay.listening)

        assert b.relay._delay == 0.01


def test_the_relay_channel_names_the_database(server):
    client = fakeredis.FakeAsyncRedis(server=server, db=3)

    assert relay_module._relay_channel(client).endswith(":3")


async def _resumed(manager, floor):
    client = _ws()
    manager.hold(client, CHANNEL)
    await manager.subscribe(client, CHANNEL)
    manager.release(client, CHANNEL, floor, [])
    return client


def _event(number):
    return {"type": "live_event", "channel": CHANNEL, "event_type": "step", "event_id": number, "payload": {}}


async def test_a_sequence_lost_after_a_resume_does_not_silence_the_client(server):
    manager, _link = _process(server)
    client = await _resumed(manager, 500)

    for number in (1, 2, 3):
        await manager._deliver_relayed(_event(number))
    await manager.drain()

    assert _numbers(client) == [1, 2, 3]
    await manager.shutdown()


async def test_a_resync_and_a_fresh_subscribe_end_the_skip(server):
    manager, _link = _process(server)
    told, resubscribed = await _resumed(manager, 5), await _resumed(manager, 5)

    await manager.subscribe(resubscribed, CHANNEL)
    await manager._deliver_relayed(_event(3))
    await manager._announce_gap()
    await manager._deliver_relayed(_event(4))
    await manager.drain()

    assert _numbers(resubscribed) == [3, 4]
    assert _numbers(told) == [4]
    await manager.shutdown()


async def test_with_no_client_the_others_are_told_once_redis_answers_again(server):
    async with _watched(server) as (a, link, on_a, on_b):
        link.down = True
        await a.publish(CHANNEL, "step", {}, durable=True)
        link.down = False
        await eventually(lambda: on_a.frames and "resync" in _kinds(on_b))

        assert _kinds(on_a) == ["live_event"]
        assert (await stream_module.ChannelEventStream().replay_since(CHANNEL, 1)).resync_required


async def test_a_publish_that_failed_on_this_side_is_owed_too(server):
    async with _watched(server) as (a, link, on_a, on_b):
        link.script_error, link.script_runs = RuntimeError("not sent"), 0

        await a.publish(CHANNEL, "step", {}, durable=True)
        await eventually(lambda: on_a.frames and "resync" in _kinds(on_b))

        assert _kinds(on_a) == ["live_event"]


async def test_with_redis_switched_off_nothing_is_owed(server, monkeypatch):
    monkeypatch.setattr(relay_module, "config", SimpleNamespace(redis=SimpleNamespace(enabled=False)))
    async with _watched(server) as (a, link, _on_a, _on_b):
        link.down = True

        await a.publish(CHANNEL, "step", {}, durable=True)

        assert (a.relay._owed, a.relay._settling) == ({}, None)


async def test_with_no_listener_and_no_client_nothing_is_owed(server):
    manager, link = _process(server)
    link.down = True

    await manager.publish(CHANNEL, "step", {}, durable=True)

    assert (manager.relay._owed, manager.relay._settling) == ({}, None)
    await manager.shutdown()


async def test_a_round_ends_at_the_first_resync_redis_does_not_take(server):
    manager, link = _process(server)
    link.down = True
    asked = []

    async def unreachable():
        asked.append(True)
        return None

    manager.relay.redis = unreachable
    manager.relay._owed = {"task:1": True, "task:2": True}

    assert await manager.relay._settle_round() is False
    assert (len(asked), set(manager.relay._owed)) == (1, {"task:1", "task:2"})
    await manager.shutdown()


@pytest.mark.parametrize("wake", ["publish", "join"])
async def test_the_wait_for_the_next_round_ends_when_redis_is_back(server, monkeypatch, wake):
    async with _watched(server) as (a, link, _on_a, on_b):
        monkeypatch.setattr(relay_module, "LIVE_RELAY_RETRY_SECONDS", 60.0)
        link.script_error, link.script_runs = RedisConnectionError("refused"), 0
        before = a.relay._wake
        await a.publish(CHANNEL, "step", {}, durable=True)
        await eventually(lambda: a.relay._wake is not before)  # the retry now waits; a wake from here counts
        assert "resync" not in _kinds(on_b)

        if wake == "publish":
            await a.publish(CHANNEL, "step", {}, durable=True)
        else:
            link.cut.set()

        await eventually(lambda: "resync" in _kinds(on_b))


@pytest.mark.parametrize(
    "error, kept",
    [
        (OutOfMemoryError("command not allowed"), True),
        (ReadOnlyError("read only replica"), True),
        (ResponseError("BUSY Redis is busy running a script"), True),
        (NoPermissionError("no permission"), False),
        (ResponseError("WRONGTYPE Operation against a key"), False),
    ],
)
async def test_only_a_refusal_that_cannot_pass_is_given_up(server, error, kept):
    manager, link = _process(server)
    link.script_error, link.script_runs = error, 0
    manager.relay._owed = {CHANNEL: True}

    assert await manager.relay._settle(CHANNEL) is not kept
    assert (CHANNEL in manager.relay._owed) is kept
    await manager.shutdown()


async def test_a_gap_in_a_mirrored_event_is_told_to_global_subscribers(server):
    async with _processes(server) as [(a, link), (b, _)]:
        on_global = _ws()
        await b.subscribe(on_global, "global")
        link.script_error, link.script_runs = RedisConnectionError("refused"), 0

        await a.publish("agent:a1", "work_claim_acquired", {}, durable=False)

        await eventually(lambda: "resync" in _kinds(on_global))
        assert [f["channel"] for f in on_global.frames] == ["global"]


async def test_more_held_events_than_can_be_handed_over_become_one_resync(server):
    manager, _link = _process(server)
    client = _ws()
    manager.hold(client, CHANNEL)
    await manager.subscribe(client, CHANNEL)

    for number in range(1, CLIENT_QUEUE_MAX + 2):
        await manager._deliver_relayed(_event(number))
    manager.release(client, CHANNEL, 0, [])
    await manager._deliver_relayed(_event(1000))
    await manager.drain()

    assert _kinds(client) == ["resync", "live_event"]
    assert _numbers(client) == [1000]
    await manager.shutdown()


async def test_periodic_work_that_hangs_does_not_hold_up_the_pings(server, monkeypatch):
    monkeypatch.setattr(relay_module, "LIVE_RELAY_PING_SECONDS", 0.02)
    monkeypatch.setattr(relay_module, "LIVE_RELAY_PING_WAIT_SECONDS", 0.5)
    started = []

    async def hang():
        started.append(True)
        await asyncio.Event().wait()  # Redis takes the command and never answers

    async with _processes(server, count=1) as [(b, link)]:
        client = _ws()
        await b.subscribe(client, CHANNEL)
        b.relay.every_ping("hang", hang)
        await eventually(lambda: started)
        link.mute = True

        await eventually(lambda: not b.relay.listening)
        link.mute = False
        await eventually(lambda: b.relay.listening and "resync" in _kinds(client))

        assert len(started) == 1  # no second run while the first goes on
