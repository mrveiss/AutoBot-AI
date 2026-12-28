# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The Redis agent inbox is ordered by priority at rest, FIFO within one, and drains the legacy list (#23266)."""

import logging
from unittest.mock import patch

import fakeredis
import pytest

from autobot_shared.eventually import eventually
from protocols import agent_channels
from protocols.agent_channels import (
    OWNERS_KEY,
    REGISTERED_KEY,
    RedisCommunicationChannel,
    inbox_key,
    queue_key,
)
from protocols.agent_communication import (
    MessageHeader,
    MessagePayload,
    MessagePriority,
    MessageType,
    StandardMessage,
)

LOW, NORMAL, HIGH, URGENT = (MessagePriority.LOW, MessagePriority.NORMAL, MessagePriority.HIGH, MessagePriority.URGENT)


@pytest.fixture
def redis_server():
    server = fakeredis.FakeServer()
    client = lambda: fakeredis.FakeRedis(server=server, decode_responses=True)  # noqa: E731 -- as production's client
    with patch.object(agent_channels, "get_redis_client", client):
        redis = client()
        seconds, micros = redis.time()
        redis.zadd(REGISTERED_KEY, {"agent_x": int(seconds) + int(micros) / 1_000_000})
        yield redis


def _msg(tag: str, priority: MessagePriority) -> StandardMessage:
    return StandardMessage(
        header=MessageHeader(message_type=MessageType.REQUEST, recipient="agent_x", priority=priority),
        payload=MessagePayload(content=tag),
    )


def _tags_at_rest(redis) -> list[str]:
    return [
        StandardMessage.from_json(raw.partition("|")[2]).payload.content
        for raw in redis.zrange(queue_key("agent_x"), 0, -1)
    ]


async def _send_all(items) -> RedisCommunicationChannel:
    sender = RedisCommunicationChannel("sender")
    sender.bind("agent_s")
    for tag, priority in items:
        assert await sender.send(_msg(tag, priority))
    return sender


@pytest.mark.asyncio
async def test_a_higher_priority_queued_behind_lower_ones_is_taken_first(redis_server):
    await _send_all([("l1", LOW), ("n1", NORMAL), ("l2", LOW), ("u1", URGENT), ("h1", HIGH)])

    assert _tags_at_rest(redis_server) == ["u1", "h1", "n1", "l1", "l2"]
    reader = RedisCommunicationChannel("reader")
    reader.bind("agent_x")
    taken = [StandardMessage.from_json(reader._pop_payload()).payload.content for _ in range(5)]
    assert taken == ["u1", "h1", "n1", "l1", "l2"]


@pytest.mark.asyncio
async def test_equal_priorities_are_delivered_fifo(redis_server):
    await _send_all([(f"m{n}", NORMAL) for n in range(12)])

    assert _tags_at_rest(redis_server) == [f"m{n}" for n in range(12)]


@pytest.mark.asyncio
async def test_byte_identical_messages_are_each_kept_not_deduplicated(redis_server):
    sender = RedisCommunicationChannel("sender")
    sender.bind("agent_s")
    same = _msg("same", NORMAL)

    for _ in range(5):
        assert await sender.send(same)

    assert redis_server.zcard(queue_key("agent_x")) == 5
    assert _tags_at_rest(redis_server) == ["same"] * 5


@pytest.mark.asyncio
async def test_over_the_cap_the_lowest_priority_is_shed_and_an_urgent_message_survives(redis_server, monkeypatch):
    monkeypatch.setattr(agent_channels, "INBOX_MAX_LENGTH", 3)

    await _send_all([("l1", LOW), ("l2", LOW), ("l3", LOW), ("u1", URGENT), ("n1", NORMAL)])

    assert _tags_at_rest(redis_server) == ["u1", "n1", "l1"]
    assert 0 < redis_server.ttl(queue_key("agent_x")) <= agent_channels.INBOX_TTL_SECONDS
    assert redis_server.ttl("autobot:agent_comm:pqseq:agent_x") > 0


@pytest.mark.asyncio
async def test_a_running_listener_delivers_the_urgent_message_first_from_a_backlog(redis_server):
    await _send_all([("l1", LOW), ("l2", LOW), ("u1", URGENT)])
    owner = RedisCommunicationChannel("owner")
    owner.bind("agent_x")
    await owner.start()
    try:
        await eventually(lambda: owner.message_queue.qsize() == 3)
        got = [(await owner.receive(1)).payload.content for _ in range(3)]
        assert got == ["u1", "l1", "l2"]
    finally:
        await owner.close()


@pytest.mark.asyncio
async def test_a_message_left_in_the_old_list_form_is_still_delivered_before_the_new_ones(redis_server):
    redis_server.rpush(inbox_key("agent_x"), _msg("old1", LOW).to_json(), _msg("old2", LOW).to_json())
    await _send_all([("new1", HIGH)])
    owner = RedisCommunicationChannel("owner")
    owner.bind("agent_x")
    await owner.start()
    try:
        await eventually(lambda: owner.message_queue.qsize() == 3)
        got = sorted([(await owner.receive(1)).payload.content for _ in range(3)])
        assert got == ["new1", "old1", "old2"]
        assert redis_server.llen(inbox_key("agent_x")) == 0
    finally:
        await owner.close()


@pytest.mark.asyncio
async def test_a_stale_takeover_counts_the_messages_in_both_forms(redis_server, caplog):
    redis_server.rpush(inbox_key("agent_x"), _msg("old", LOW).to_json())
    await _send_all([("new", HIGH)])
    redis_server.hset(OWNERS_KEY, "agent_x", "dead-instance")
    redis_server.zadd(REGISTERED_KEY, {"agent_x": 1.0})  # long past REGISTRATION_TTL_SECONDS
    owner = RedisCommunicationChannel("owner")
    owner.bind("agent_x")

    with caplog.at_level(logging.WARNING, logger=agent_channels.logger.name):
        await owner.start()
    try:
        assert "2 messages were waiting" in caplog.text
    finally:
        await owner.close()
