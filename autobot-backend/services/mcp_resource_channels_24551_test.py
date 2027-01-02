# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A followed MCP resource: its channel, who may follow it, delivery across processes and the end (#24551).

Two real ``LiveEventManager`` instances stand for two processes that share one fakeredis server.
"""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import fakeredis
import pytest
from starlette.websockets import WebSocketState

import live_event_manager as manager_module
from api import filesystem_mcp, live_events, mcp_channel_access
from autobot_shared.eventually import eventually
from autobot_shared.ssot_constants import TTL_10_SECONDS
from events import channel_stream as stream_module
from events import live_relay as relay_module
from live_event_manager import LiveEventManager
from services import mcp_resource_channels as channels
from services import mcp_subscription_manager as subscriptions
from services.mcp_subscription_manager import MCPSubscriptionManager
from testkit.redis_standin import hand_out

URI = "file:///srv/shared/notes.txt"
ADMIN = {"username": "root", "role": "admin"}
USER = {"username": "sam", "role": "user"}


@pytest.fixture
def server():
    return fakeredis.FakeServer()


@pytest.fixture
def redis(server, monkeypatch):
    client = fakeredis.FakeAsyncRedis(server=server, decode_responses=True)
    hand_out(monkeypatch, client, channels, relay_module, stream_module)
    stream = stream_module.ChannelEventStream()
    for module in (manager_module, live_events):
        monkeypatch.setattr(module, "get_channel_event_stream", lambda: stream)
    monkeypatch.setattr(filesystem_mcp, "is_path_allowed", lambda path: path == "/srv/shared/notes.txt")
    return client


@asynccontextmanager
async def _processes():
    here, there = LiveEventManager(), LiveEventManager()
    try:
        for manager in (here, there):
            manager.relay.start()
        await eventually(lambda: here.relay.listening and there.relay.listening)
        yield here, there
    finally:
        for manager in (here, there):
            await manager.shutdown()


def _socket():
    ws = MagicMock(client_state=WebSocketState.CONNECTED)
    ws.send_json = AsyncMock()
    return ws


def _events(ws):
    return [call.args[0] for call in ws.send_json.await_args_list if call.args[0].get("type") == "live_event"]


def test_the_bus_admits_the_channel_of_a_resource():
    assert manager_module._is_valid_channel(channels.mcp_resource_channel(URI))


async def test_a_change_reaches_a_subscriber_of_another_process(redis, monkeypatch):
    async with _processes() as (here, there):
        monkeypatch.setattr(subscriptions, "publish_live_event", here.publish)
        manager, ws = MCPSubscriptionManager(), _socket()
        await manager.subscribe("session-1", URI)
        assert await there.subscribe(ws, channels.mcp_resource_channel(URI))

        await manager.publish_change(URI, "modified", {})

        await eventually(lambda: _events(ws), message="the change did not arrive")
        assert _events(ws)[0]["event_type"] == "mcp_resource_changed"


async def test_a_process_without_the_subscription_applies_the_read_rule(redis, monkeypatch):
    channel = channels.mcp_resource_channel(URI)
    await MCPSubscriptionManager().subscribe("session-1", URI)
    monkeypatch.setattr(subscriptions, "get_mcp_subscription_manager", MCPSubscriptionManager)

    assert await live_events._authorize_channel(channel, ADMIN) is True
    assert await live_events._authorize_channel(channel, USER) is False


async def test_a_path_the_read_route_refuses_is_refused(redis):
    uri = "file:///srv/elsewhere.txt"
    await MCPSubscriptionManager().subscribe("session-1", uri)

    assert await live_events._authorize_channel(channels.mcp_resource_channel(uri), ADMIN) is False


@pytest.mark.parametrize("caller", [ADMIN, USER, None])
async def test_an_unknown_channel_is_refused(redis, caller):
    assert await live_events._authorize_channel("mcp:resource:0123456789abcdef", caller) is False


async def test_a_knowledge_fact_is_followed_by_whoever_may_read_it(redis, monkeypatch):
    from api import knowledge_mcp, knowledge_mcp_reads

    async def readable(_kb, fact_id, caller):
        return "text" if caller["username"] == "sam" and fact_id == "f1" else None

    monkeypatch.setattr(knowledge_mcp_reads, "readable_fact_content", readable)
    monkeypatch.setattr(knowledge_mcp, "_live_knowledge_base", AsyncMock(return_value=object()))
    await MCPSubscriptionManager().subscribe("session-1", "kb://doc/f1")
    channel = channels.mcp_resource_channel("kb://doc/f1")

    assert await live_events._authorize_channel(channel, USER) is True
    assert await live_events._authorize_channel(channel, ADMIN) is False


async def test_the_three_subscribe_routes_hand_out_the_one_channel_name(redis, monkeypatch):
    from api import git_mcp, knowledge_mcp

    monkeypatch.setattr(filesystem_mcp, "_validated_path", lambda path: path)
    monkeypatch.setattr(git_mcp, "_allowed_resource", lambda _uri: None)
    monkeypatch.setattr(subscriptions, "get_mcp_subscription_manager", MCPSubscriptionManager)
    for route, uri in (
        (filesystem_mcp.subscribe_resource_mcp, URI),
        (git_mcp.subscribe_git_resource, "git:///srv/repo/branch/main"),
        (knowledge_mcp.subscribe_kb_resource, "kb://stats"),
    ):
        request = SimpleNamespace(uri=uri, session_id="session-1")
        gate = () if route is knowledge_mcp.subscribe_kb_resource else (True,)
        reply = await route(request, *gate, ADMIN)

        assert reply["channel"] == channels.mcp_resource_channel(uri)
        assert await live_events._authorize_channel(reply["channel"], ADMIN) is True


async def test_leaving_through_another_process_ends_the_subscription(redis, monkeypatch):
    holder, other = MCPSubscriptionManager(), MCPSubscriptionManager()
    monkeypatch.setattr(subscriptions, "get_mcp_subscription_manager", MCPSubscriptionManager)
    await holder.subscribe("session-1", URI)
    assert await holder._ended_elsewhere(URI) is False

    await other.unsubscribe("session-1", URI)

    assert await holder._ended_elsewhere(URI) is True
    assert holder.subscribed_uri(channels.mcp_resource_channel(URI)) is None
    assert await live_events._authorize_channel(channels.mcp_resource_channel(URI), ADMIN) is False


async def test_without_redis_the_own_subscription_is_still_known(monkeypatch):
    hand_out(monkeypatch, None, channels)
    monkeypatch.setattr(filesystem_mcp, "is_path_allowed", lambda _path: True)
    manager = MCPSubscriptionManager()
    monkeypatch.setattr(subscriptions, "get_mcp_subscription_manager", lambda: manager)
    await manager.subscribe("session-1", URI)

    assert await manager._ended_elsewhere(URI) is False
    assert await live_events._authorize_channel(channels.mcp_resource_channel(URI), ADMIN) is True


async def test_a_subscription_is_ended_by_its_owner(redis, monkeypatch):
    monkeypatch.setattr(filesystem_mcp, "_validated_path", lambda path: path)
    manager = MCPSubscriptionManager()
    monkeypatch.setattr(subscriptions, "get_mcp_subscription_manager", lambda: manager)
    channel = channels.mcp_resource_channel(URI)
    request = SimpleNamespace(uri=URI, session_id="session-1")
    owner, other = {"username": "root", "role": "admin"}, {"username": "ada", "role": "admin"}
    await filesystem_mcp.subscribe_resource_mcp(request, True, owner)

    await filesystem_mcp.unsubscribe_resource_mcp(request, True, other)
    assert manager.subscribed_uri(channel) == URI
    assert await channels.recorded_uri(channel) == URI

    await filesystem_mcp.unsubscribe_resource_mcp(request, True, owner)
    assert manager.subscribed_uri(channel) is None
    assert await channels.recorded_uri(channel) is None


async def _two_followers(monkeypatch, tmp_path):
    """Two processes that watch one followed file, and what they publish."""
    published = AsyncMock(return_value=1)
    monkeypatch.setattr(subscriptions, "publish_live_event", published)
    channels.register_file_watch_rule(lambda _path: True)
    path = tmp_path / "notes.txt"
    await asyncio.to_thread(path.write_text, "one", encoding="utf-8")
    holder, other = MCPSubscriptionManager(), MCPSubscriptionManager()
    for manager in (holder, other):
        monkeypatch.setattr(manager, "_ensure_file_watcher", AsyncMock())  # the test takes the looks
    await holder.subscribe("session-1", f"file://{path}")
    await other.follow_recorded(f"file://{path}")
    return holder, other, path, published


async def test_one_process_publishes_a_change_and_another_takes_over(redis, monkeypatch, tmp_path):
    holder, other, path, published = await _two_followers(monkeypatch, tmp_path)
    uri = f"file://{path}"
    first, second = channels.watch_lease(uri), channels.watch_lease(uri)

    await holder._look(uri, path, first, 0.0)
    await other._look(uri, path, second, 0.0)
    assert published.await_count == 1

    await first.release()
    await other._look(uri, path, second, 0.0)
    assert published.await_count == 2


async def test_a_file_that_may_no_longer_be_read_is_not_followed(redis, monkeypatch, tmp_path):
    holder, _other, path, published = await _two_followers(monkeypatch, tmp_path)
    uri = f"file://{path}"
    channels.register_file_watch_rule(lambda _path: False)

    keep_going, _mtime = await holder._look(uri, path, channels.watch_lease(uri), 0.0)

    assert keep_going is False and published.await_count == 0
    assert holder.subscribed_uri(channels.mcp_resource_channel(uri)) is None
    assert await channels.recorded_uri(channels.mcp_resource_channel(uri)) is None


async def test_a_record_runs_out_unless_a_followers_socket_renews_it(redis, monkeypatch):
    channel = channels.mcp_resource_channel("kb://stats")
    key = channels.RECORD_KEY_PREFIX + channel.removeprefix(channels.CHANNEL_PREFIX)
    await MCPSubscriptionManager().subscribe("session-1", "kb://stats")
    await redis.expire(key, TTL_10_SECONDS)

    assert await channels.still_followed("kb://stats") is True
    assert await redis.ttl(key) <= TTL_10_SECONDS  # a watcher looking does not renew
    live = LiveEventManager()
    assert await live.subscribe(_socket(), channel)
    await mcp_channel_access.keep_followed(live)

    assert await redis.ttl(key) > TTL_10_SECONDS
    await live.shutdown()


async def test_a_kb_subscription_takes_the_read_rule_of_the_fact(redis, monkeypatch):
    from api import knowledge_mcp, knowledge_mcp_reads

    async def readable(_kb, fact_id, caller):
        return "text" if caller["username"] == "sam" else None

    monkeypatch.setattr(knowledge_mcp_reads, "readable_fact_content", readable)
    monkeypatch.setattr(knowledge_mcp, "_live_knowledge_base", AsyncMock(return_value=object()))
    manager = MCPSubscriptionManager()
    monkeypatch.setattr(subscriptions, "get_mcp_subscription_manager", lambda: manager)
    request = SimpleNamespace(uri="kb://doc/f1", session_id="session-1")
    channel = channels.mcp_resource_channel(request.uri)

    assert (await knowledge_mcp.subscribe_kb_resource(request, ADMIN))["success"] is False
    assert await channels.recorded_uri(channel) is None
    assert (await knowledge_mcp.subscribe_kb_resource(request, USER))["success"] is True


@pytest.mark.parametrize("sessions", [["0"] * 12, [str(n) for n in range(12)], ["0", "1"] * 6])
async def test_a_caller_keeps_the_newest_of_a_limited_number_of_subscriptions(redis, monkeypatch, sessions):
    monkeypatch.setattr(subscriptions, "MCP_SUBSCRIPTIONS_PER_CALLER", 2)
    manager = MCPSubscriptionManager()

    for number, session in enumerate(sessions):
        await manager.subscribe(f"root:{session}", f"kb://doc/{number}")
    await manager.subscribe("sam:0", "kb://doc/other")

    assert set(manager._subscriptions) == {"kb://doc/10", "kb://doc/11", "kb://doc/other"}
    assert await channels.recorded_uri(channels.mcp_resource_channel("kb://doc/0")) is None


async def test_a_refused_caller_does_not_renew_the_record(redis):
    uri = "file:///srv/shared/notes.txt"
    channel = channels.mcp_resource_channel(uri)
    key = channels.RECORD_KEY_PREFIX + channel.removeprefix(channels.CHANNEL_PREFIX)
    await MCPSubscriptionManager().subscribe("session-1", uri)
    await redis.expire(key, TTL_10_SECONDS)

    assert await live_events._authorize_channel(channel, USER) is False
    assert await redis.ttl(key) <= TTL_10_SECONDS
    assert await live_events._authorize_channel(channel, ADMIN) is True
    assert await redis.ttl(key) > TTL_10_SECONDS


async def test_a_watcher_that_ends_is_started_again(redis, monkeypatch, tmp_path):
    uri = f"file://{tmp_path / 'notes.txt'}"
    manager = MCPSubscriptionManager()
    monkeypatch.setattr(manager, "_look", AsyncMock(side_effect=RuntimeError("boom")))
    await manager.subscribe("session-1", uri)

    await eventually(lambda: uri not in manager._file_watchers, deadline=5.0)
    await manager.follow_recorded(uri)

    assert uri in manager._file_watchers
    await manager.shutdown()


async def test_shutdown_ends_the_watchers(redis, tmp_path):
    uri = f"file://{tmp_path / 'notes.txt'}"
    manager = MCPSubscriptionManager()
    await manager.subscribe("session-1", uri)
    watcher = manager._file_watchers[uri]

    await manager.shutdown()

    assert watcher.done() and manager._file_watchers == {}
