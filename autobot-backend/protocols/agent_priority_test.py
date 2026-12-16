# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``MessageHeader.priority`` decides delivery order; equal priority stays FIFO (#23261)."""

from unittest.mock import patch

import fakeredis
import pytest

from autobot_shared.eventually import eventually
from protocols import agent_channels
from protocols.agent_channels import (
    DirectCommunicationChannel,
    PriorityBacklog,
    PriorityInbox,
    RedisCommunicationChannel,
    _priority_rank,
)
from protocols.agent_communication import (
    AgentCommunicationProtocol,
    AgentIdentity,
    MessageHeader,
    MessagePayload,
    MessagePriority,
    StandardMessage,
)

LOW, NORMAL, HIGH, URGENT = MessagePriority.LOW, MessagePriority.NORMAL, MessagePriority.HIGH, MessagePriority.URGENT


def _msg(tag: str, priority: MessagePriority, recipient: str = "agent_r") -> StandardMessage:
    return StandardMessage(
        header=MessageHeader(priority=priority, recipient=recipient), payload=MessagePayload(content=tag)
    )


async def _drain(channel) -> list[str]:
    tags = []
    while (message := await channel.receive(timeout=0.05)) is not None:
        tags.append(message.payload.content)
    return tags


@pytest.mark.asyncio
async def test_a_higher_priority_is_delivered_before_queued_lower_ones():
    inbox = PriorityInbox()
    for tag, priority in (("low", LOW), ("normal", NORMAL), ("urgent", URGENT), ("high", HIGH)):
        await inbox.put(_msg(tag, priority))

    assert [(await inbox.get()).payload.content for _ in range(4)] == ["urgent", "high", "normal", "low"]


@pytest.mark.asyncio
async def test_equal_priority_stays_fifo():
    inbox = PriorityInbox()
    for tag in ("first", "second", "third"):
        await inbox.put(_msg(tag, NORMAL))
    await inbox.put(_msg("later-high", HIGH))
    await inbox.put(_msg("fourth", NORMAL))

    order = [(await inbox.get()).payload.content for _ in range(5)]

    assert order == ["later-high", "first", "second", "third", "fourth"]


@pytest.mark.asyncio
async def test_the_direct_channel_delivers_by_priority_to_its_recipient():
    owner, sender = DirectCommunicationChannel("r_direct"), DirectCommunicationChannel("s_direct")
    owner.bind("agent_r")
    try:
        for tag, priority in (("a", LOW), ("b", HIGH), ("c", LOW), ("d", HIGH)):
            assert await sender.send(_msg(tag, priority))

        assert await _drain(owner) == ["b", "d", "a", "c"]
    finally:
        await owner.close()


@pytest.mark.asyncio
async def test_the_redis_channel_orders_what_it_has_already_read_from_the_fifo_list():
    server = fakeredis.FakeServer()
    client = lambda: fakeredis.FakeRedis(server=server, decode_responses=True)  # noqa: E731
    with patch.object(agent_channels, "get_redis_client", client):
        owner, sender = RedisCommunicationChannel("r_redis"), RedisCommunicationChannel("s_redis")
        owner.bind("agent_r")
        await owner.start()
        try:
            for tag, priority in (("a", LOW), ("b", HIGH), ("c", NORMAL)):
                assert await sender.send(_msg(tag, priority))
            await eventually(lambda: owner.message_queue.qsize() == 3)

            assert await _drain(owner) == ["b", "c", "a"]
        finally:
            await owner.close()


def test_the_handler_backlog_takes_the_highest_priority_first_and_clears():
    backlog = PriorityBacklog()
    for tag, priority in (("a", NORMAL), ("b", HIGH), ("c", NORMAL)):
        backlog.append((_msg(tag, priority), "ch"))

    assert len(backlog) == 3 and backlog
    assert [backlog.popleft()[0].payload.content for _ in range(3)] == ["b", "a", "c"]
    backlog.append((_msg("d", LOW), "ch"))
    backlog.clear()
    assert not backlog


def test_the_protocol_backlog_is_a_priority_backlog():
    protocol = AgentCommunicationProtocol(AgentIdentity(agent_id="agent_x", agent_type="t"))

    assert isinstance(protocol._backlog, PriorityBacklog)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, NORMAL),
        (3, HIGH),
        ("3", HIGH),
        ("MessagePriority.URGENT", URGENT),
        ("junk", NORMAL),
        (99, NORMAL),
        (object(), NORMAL),
    ],
    ids=["none", "int", "numeric str", "enum name str", "unknown str", "unknown int", "non-numeric"],
)
def test_a_priority_that_is_not_an_enum_ranks_as_its_parsed_value_or_normal(raw, expected):
    message = _msg("x", NORMAL)
    message.header.priority = raw

    assert _priority_rank(message) == -expected.value


def _full(*priorities: MessagePriority) -> PriorityBacklog:
    backlog = PriorityBacklog()
    for index, priority in enumerate(priorities):
        backlog.append((_msg(f"m{index}", priority), "ch"))
    return backlog


def test_a_full_backlog_drops_its_lowest_newest_entry_for_a_higher_priority_arrival():
    backlog = _full(LOW, NORMAL, LOW)

    dropped = backlog.displace((_msg("crit", MessagePriority.CRITICAL), "ch"))

    assert dropped[0].payload.content == "m2", "the newest of the lowest rank goes"
    assert len(backlog) == 3
    assert [backlog.popleft()[0].payload.content for _ in range(3)] == ["crit", "m1", "m0"]


@pytest.mark.parametrize("queued", [(NORMAL, LOW), (NORMAL, NORMAL)], ids=["equal to the lowest", "below the lowest"])
def test_a_full_backlog_drops_an_arrival_that_does_not_outrank_its_lowest(queued):
    backlog = _full(*queued)
    arriving = (_msg("late", LOW), "ch")

    assert backlog.displace(arriving) is arriving
    assert len(backlog) == 2
    assert "late" not in [backlog.popleft()[0].payload.content for _ in range(2)]
