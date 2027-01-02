# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The real redis-py clients against a small server on loopback that speaks the replies they need."""

import asyncio
import contextlib
import threading
import time

import pytest
import redis
import redis.asyncio

from autobot_shared import redis_subscription
from autobot_shared.redis_subscription import subscription_messages, subscription_messages_sync

_CHANNEL = b"news"
_SOCKET_TIMEOUT = 0.2
_WAIT = 0.6  # several socket timeouts
_DEADLINE = 30.0


def _bulk(value: bytes) -> bytes:
    return b"$%d\r\n%s\r\n" % (len(value), value)


_CONFIRMED = b"*3\r\n" + _bulk(b"subscribe") + _bulk(_CHANNEL) + b":1\r\n"
_PONG = b"*2\r\n" + _bulk(b"pong") + _bulk(b"")
_MESSAGE = b"*3\r\n" + _bulk(b"message") + _bulk(_CHANNEL) + _bulk(b"hello")


class _Server:
    """Confirms subscriptions and answers PING.

    *publish_after* PINGs it sends one message. With *mute_first* the first connection gets no PING answered,
    and the next one gets the message right after its confirmation.
    """

    def __init__(self, *, publish_after: int = 0, mute_first: bool = False) -> None:
        self.publish_after, self.mute_first = publish_after, mute_first
        self.connections = self.pings = 0

    async def serve(self, reader, writer) -> None:
        subscribed_at = None
        with contextlib.suppress(ConnectionError, asyncio.IncompleteReadError):
            while True:
                command = await self._command(reader)
                if command == b"SUBSCRIBE":
                    self.connections += 1
                    subscribed_at = self.connections
                    writer.write(_CONFIRMED + (_MESSAGE if self.mute_first and subscribed_at > 1 else b""))
                elif command == b"PING":
                    writer.write(self._answer_ping(subscribed_at))
                else:
                    writer.write(b"+OK\r\n")  # the client's own handshake
                await writer.drain()
        writer.close()

    def _answer_ping(self, connection) -> bytes:
        if self.mute_first and connection == 1:
            return b""
        self.pings += 1
        return _PONG + (_MESSAGE if self.pings == self.publish_after else b"")

    @staticmethod
    async def _command(reader) -> bytes:
        words = int((await reader.readuntil(b"\r\n"))[1:])
        parts = []
        for _ in range(words):
            size = int((await reader.readuntil(b"\r\n"))[1:])
            parts.append((await reader.readexactly(size + 2))[:-2])
        return parts[0].upper()


def _client_options(port: int) -> dict:
    return {"host": "127.0.0.1", "port": port, "protocol": 2, "socket_timeout": _SOCKET_TIMEOUT}


@pytest.fixture(autouse=True)
def short_wait(monkeypatch):
    monkeypatch.setattr(redis_subscription, "SUBSCRIPTION_WAIT_SECONDS", _WAIT)


async def _read_until_message(server_options: dict) -> tuple[_Server, list[str]]:
    server = _Server(**server_options)
    listening = await asyncio.start_server(server.serve, "127.0.0.1", 0)
    client = redis.asyncio.Redis(**_client_options(listening.sockets[0].getsockname()[1]))
    pubsub, seen = client.pubsub(), []
    try:
        await pubsub.subscribe(_CHANNEL)
        async with asyncio.timeout(_DEADLINE):
            async for message in subscription_messages(pubsub):
                seen.append(message["type"])
                if message["type"] == "message":
                    assert message["data"] == b"hello"
                    break
    finally:
        await pubsub.aclose()
        await client.aclose()
        listening.close()
    return server, seen


@pytest.mark.asyncio
async def test_a_quiet_subscription_keeps_its_connection_and_receives():
    server, seen = await _read_until_message({"publish_after": 2})

    assert server.connections == 1
    assert seen.count("subscribe") == 1 and "pong" in seen and seen[-1] == "message"


@pytest.mark.asyncio
async def test_a_link_that_answers_nothing_is_dropped_and_subscribed_again():
    server, seen = await _read_until_message({"mute_first": True})

    assert server.connections == 2
    assert seen == ["subscribe", "subscribe", "message"]


@pytest.mark.asyncio
async def test_stopped_ends_the_wait():
    server = _Server()
    listening = await asyncio.start_server(server.serve, "127.0.0.1", 0)
    client = redis.asyncio.Redis(**_client_options(listening.sockets[0].getsockname()[1]))
    pubsub, stop = client.pubsub(), asyncio.Event()
    try:
        await pubsub.subscribe(_CHANNEL)
        async with asyncio.timeout(_DEADLINE):
            async for _message in subscription_messages(pubsub, stopped=stop.is_set):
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
    "options,connections,confirmations",
    [({"publish_after": 2}, 1, 1), ({"mute_first": True}, 2, 2)],
    ids=["quiet", "dead-link"],
)
def test_the_synchronous_client_behaves_the_same(threaded_server, options, connections, confirmations):
    server, port = threaded_server(**options)
    client = redis.Redis(**_client_options(port))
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

    assert seen[-1] == "message" and seen.count("subscribe") == confirmations
    assert server.connections == connections
