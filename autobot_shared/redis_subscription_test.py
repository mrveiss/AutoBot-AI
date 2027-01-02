# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The real redis-py clients against a small server on loopback that speaks the replies they need."""

import asyncio
import contextlib
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import redis
import redis.asyncio

from autobot_shared import redis_subscription
from autobot_shared.redis_subscription import subscription_messages, subscription_messages_sync
from autobot_shared.testkit.fake_pubsub import QueuePubSub, QueueSyncPubSub

_CHANNEL = b"news"
# Both over a second, so a stall of one on a loaded runner turns nothing red.
_SOCKET_TIMEOUT = 1.1
_WAIT = 1.2  # a quiet stretch outlasts the socket timeout
_DEADLINE = 30.0


def _bulk(value: bytes) -> bytes:
    return b"$%d\r\n%s\r\n" % (len(value), value)


def _frame(protocol: int, *words: bytes) -> bytes:
    """A pub/sub frame: a RESP2 array, or a RESP3 push. A confirmation's count is an integer."""
    head = b"%s%d\r\n" % (b">" if protocol == 3 else b"*", len(words))
    return head + b"".join(b":%s\r\n" % word if word.isdigit() else _bulk(word) for word in words)


def _confirmed(protocol: int) -> bytes:
    return _frame(protocol, b"subscribe", _CHANNEL, b"1")


def _message(protocol: int) -> bytes:
    return _frame(protocol, b"message", _CHANNEL, b"hello")


def _pong(protocol: int) -> bytes:
    return b"+PONG\r\n" if protocol == 3 else _frame(protocol, b"pong", b"")


class _Server:
    """Confirms subscriptions and answers PING, in the protocol the connection asked for with HELLO.

    *publish_after* PINGs it sends one message. With *mute_first* the first connection gets no PING answered,
    and the next one gets the message right after its confirmation.
    """

    def __init__(self, *, publish_after: int = 0, mute_first: bool = False) -> None:
        self.publish_after, self.mute_first = publish_after, mute_first
        self.connections = self.pings = 0

    async def serve(self, reader, writer) -> None:
        subscribed_at, protocol = None, 2
        with contextlib.suppress(ConnectionError, asyncio.IncompleteReadError):
            while True:
                command = await self._command(reader)
                if command == b"SUBSCRIBE":
                    self.connections += 1
                    subscribed_at = self.connections
                    again = self.mute_first and subscribed_at > 1
                    writer.write(_confirmed(protocol) + (_message(protocol) if again else b""))
                elif command == b"PING":
                    writer.write(self._answer_ping(subscribed_at, protocol))
                elif command == b"HELLO":
                    protocol = 3
                    writer.write(b"%1\r\n" + _bulk(b"proto") + b":3\r\n")
                else:
                    writer.write(b"+OK\r\n")  # the rest of the client's handshake
                await writer.drain()
        writer.close()

    def _answer_ping(self, connection, protocol) -> bytes:
        if self.mute_first and connection == 1:
            return b""
        self.pings += 1
        return _pong(protocol) + (_message(protocol) if self.pings == self.publish_after else b"")

    @staticmethod
    async def _command(reader) -> bytes:
        words = int((await reader.readuntil(b"\r\n"))[1:])
        parts = []
        for _ in range(words):
            size = int((await reader.readuntil(b"\r\n"))[1:])
            parts.append((await reader.readexactly(size + 2))[:-2])
        return parts[0].upper()


def _client_options(port: int, protocol: int) -> dict:
    """RESP3 with decoded responses is how the application connects; RESP2 is what older clients speak."""
    return {
        "host": "127.0.0.1",
        "port": port,
        "protocol": protocol,
        "decode_responses": protocol == 3,
        "socket_timeout": _SOCKET_TIMEOUT,
    }


def _text(value) -> str:
    return value.decode() if isinstance(value, bytes) else value


@pytest.fixture
def short_wait(monkeypatch):
    monkeypatch.setattr(redis_subscription, "SUBSCRIPTION_WAIT_SECONDS", _WAIT)


async def _read_until_message(protocol: int, **server_options) -> tuple[_Server, list[str]]:
    server = _Server(**server_options)
    listening = await asyncio.start_server(server.serve, "127.0.0.1", 0)
    client = redis.asyncio.Redis(**_client_options(listening.sockets[0].getsockname()[1], protocol))
    pubsub, seen = client.pubsub(), []
    try:
        await pubsub.subscribe(_CHANNEL)
        async with asyncio.timeout(_DEADLINE):
            async for message in subscription_messages(pubsub):
                seen.append(message["type"])
                if message["type"] == "message":
                    assert _text(message["data"]) == "hello"
                    break
    finally:
        await pubsub.aclose()
        await client.aclose()
        listening.close()
    return server, seen


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", [2, 3], ids=["resp2", "resp3"])
async def test_a_quiet_subscription_keeps_its_connection_and_receives(short_wait, protocol):
    server, seen = await _read_until_message(protocol, publish_after=2)

    assert server.connections == 1
    assert seen == ["subscribe", "pong", "pong", "message"]


@pytest.mark.asyncio
async def test_a_link_that_answers_nothing_is_dropped_and_subscribed_again(short_wait):
    server, seen = await _read_until_message(2, mute_first=True)

    assert server.connections == 2
    assert seen == ["subscribe", "subscribe", "message"]


@pytest.mark.asyncio
async def test_stopped_ends_the_wait(short_wait):
    server = _Server()
    listening = await asyncio.start_server(server.serve, "127.0.0.1", 0)
    client = redis.asyncio.Redis(**_client_options(listening.sockets[0].getsockname()[1], 2))
    pubsub, stop = client.pubsub(), asyncio.Event()
    try:
        await pubsub.subscribe(_CHANNEL)
        async with asyncio.timeout(_DEADLINE):
            async for _received in subscription_messages(pubsub, stopped=stop.is_set):
                stop.set()
    finally:
        await pubsub.aclose()
        await client.aclose()
        listening.close()


@pytest.fixture
def threaded_server():
    """Start a server on its own loop in a thread, for the synchronous client."""
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    started = []

    def _start(**options):
        server = _Server(**options)
        serving = asyncio.run_coroutine_threadsafe(asyncio.start_server(server.serve, "127.0.0.1", 0), loop)
        listening = serving.result(_DEADLINE)
        started.append(listening)
        return server, listening.sockets[0].getsockname()[1]

    yield _start
    for listening in started:
        loop.call_soon_threadsafe(listening.close)
    loop.call_soon_threadsafe(loop.stop)
    thread.join(_DEADLINE)


@pytest.mark.parametrize(
    "protocol,options,seen_types",
    [
        (2, {"publish_after": 2}, ["subscribe", "pong", "pong", "message"]),
        (3, {"publish_after": 2}, ["subscribe", "pong", "pong", "message"]),
        (2, {"mute_first": True}, ["subscribe", "subscribe", "message"]),
    ],
    ids=["quiet-resp2", "quiet-resp3", "dead-link"],
)
def test_the_synchronous_client_behaves_the_same(short_wait, threaded_server, protocol, options, seen_types):
    server, port = threaded_server(**options)
    client = redis.Redis(**_client_options(port, protocol))
    pubsub, seen = client.pubsub(), []
    deadline = time.monotonic() + _DEADLINE
    try:
        pubsub.subscribe(_CHANNEL)
        for message in subscription_messages_sync(pubsub, stopped=lambda: time.monotonic() > deadline):
            seen.append(message["type"])
            if message["type"] == "message":
                break
    finally:
        pubsub.close()
        client.close()

    assert seen == seen_types
    assert server.connections == seen_types.count("subscribe")


class _Unread(QueuePubSub):
    """A stalled process: a timed wait ends with nothing read, while answers pile up in the buffer.

    With *close_on* the subscription is closed during that wait: "quiet" in the first, "last" in the last look.
    """

    def __init__(self, close_on: str = "") -> None:
        super().__init__()
        self.close_on = close_on
        self.connection = SimpleNamespace(disconnect=AsyncMock())

    async def get_message(self, ignore_subscribe_messages=False, timeout=0.0):
        if timeout == 0:
            if self.close_on == "last":
                self.channels = []
                return None
            return await super().get_message(timeout=0)
        await asyncio.sleep(timeout)
        if self.close_on == "quiet":
            self.channels = []
        return None


@pytest.fixture
def instant_wait(monkeypatch):
    monkeypatch.setattr(redis_subscription, "SUBSCRIPTION_WAIT_SECONDS", 0.01)


async def _drain_unread(pubsub: _Unread, limit: int) -> list[str]:
    await pubsub.subscribe("news")
    seen = []
    async with asyncio.timeout(_DEADLINE):
        async for message in subscription_messages(pubsub):
            seen.append(message["type"])
            if len(seen) == limit:
                break
    return seen


@pytest.mark.asyncio
async def test_what_is_already_in_the_buffer_keeps_the_link(instant_wait):
    pubsub = _Unread()

    seen = await _drain_unread(pubsub, 2)

    assert seen == ["subscribe", "pong"]
    pubsub.connection.disconnect.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("close_on,pings", [("quiet", 0), ("last", 1)], ids=["before-ping", "before-drop"])
async def test_a_subscription_closed_meanwhile_ends_without_a_new_connection(instant_wait, close_on, pings):
    pubsub = _Unread(close_on)

    await _drain_unread(pubsub, 99)

    assert pubsub.pings == pings
    pubsub.connection.disconnect.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_message_behind_the_clients_own_health_check_replies_is_not_lost(instant_wait):
    pubsub = _Unread()
    pubsub.channels = ["news"]
    for received in (None, None, {"type": "message", "data": "hello"}):  # None: what the client makes of such a reply
        pubsub.queue.put_nowait(received)

    async with asyncio.timeout(_DEADLINE):
        first = await anext(subscription_messages(pubsub))

    assert first["type"] == "message"
    pubsub.connection.disconnect.assert_not_awaited()


class _UnreadSync(QueueSyncPubSub):
    """:class:`_Unread` for the synchronous client."""

    def __init__(self) -> None:
        super().__init__()
        self.connection = SimpleNamespace(disconnect=Mock())

    def get_message(self, ignore_subscribe_messages=False, timeout=0.0):
        if timeout == 0:
            return super().get_message(timeout=0)
        time.sleep(timeout)
        return None


def test_the_synchronous_client_does_not_lose_it_either(instant_wait):
    pubsub = _UnreadSync()
    pubsub.channels = ["news"]
    for received in (None, None, {"type": "message", "data": "hello"}):
        pubsub.queue.put_nowait(received)

    first = next(subscription_messages_sync(pubsub))

    assert first["type"] == "message"
    pubsub.connection.disconnect.assert_not_called()
