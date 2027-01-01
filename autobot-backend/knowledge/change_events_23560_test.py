# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The knowledge-change event: noted where a write commits, sent only to those who may read it (#23560)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from starlette.websockets import WebSocketState

import live_event_manager as lem
from api.live_events import _authorize_channel
from autobot_memory_graph.entities import EntityOperationsMixin
from autobot_memory_graph.relations import RelationOperationsMixin
from knowledge import change_events, fact_store
from models.knowledge_fact import KnowledgeFact
from testkit.fake_async_session import FakeAsyncSession, FakeResult

_CHANNEL = change_events.KNOWLEDGE_CHANGES_CHANNEL
_ALICE = {"username": "alice", "user_id": "alice", "role": "user"}
_BOB = {"username": "bob", "user_id": "bob", "role": "user"}
_ADMIN = {"username": "root", "user_id": "root", "role": "admin"}
_PRIVATE = {"owner_id": "alice", "visibility": "private"}
_PUBLIC = {"owner_id": "alice", "visibility": "system"}


class _Socket:
    def __init__(self, principal) -> None:
        self.client_state = WebSocketState.CONNECTED
        self.state = SimpleNamespace(live_principal=principal)
        self.messages: list[dict] = []

    async def send_json(self, message: dict) -> None:
        self.messages.append(message)

    def ids(self) -> list[str]:
        return [change["id"] for message in self.messages for change in message["payload"]["changes"]]


class _Stream:
    async def next_event_id(self, channel: str) -> int:
        return 7


@pytest.fixture(autouse=True)
async def nothing_pending(monkeypatch):
    """Each test flushes by hand: no window runs out in the middle of one."""
    monkeypatch.setattr(change_events, "COALESCE_SECONDS", 60.0)
    change_events._pending.clear()
    yield
    change_events._pending.clear()
    if change_events._flush_task is not None:
        change_events._flush_task.cancel()


@pytest.fixture
def published(monkeypatch) -> AsyncMock:
    publish = AsyncMock()
    monkeypatch.setattr("events.bus.publish_event", publish)
    return publish


@pytest.fixture
async def sockets(monkeypatch):
    """Alice, Bob and an administrator, subscribed through the real manager."""
    monkeypatch.setattr(lem, "get_channel_event_stream", lambda: _Stream())
    manager = lem.LiveEventManager()
    monkeypatch.setattr("events.bus.get_live_event_manager", lambda: manager)
    people = {name: _Socket(user) for name, user in (("alice", _ALICE), ("bob", _BOB), ("admin", _ADMIN))}
    for socket in people.values():
        await manager.subscribe(socket, _CHANNEL)

    async def deliver() -> None:
        await change_events.flush()
        await manager.drain()

    yield SimpleNamespace(deliver=deliver, manager=manager, **people)
    await manager.shutdown()


@pytest.fixture
def stored(monkeypatch) -> FakeAsyncSession:
    row = KnowledgeFact(id="old", content="c", metadata_json=dict(_PRIVATE), content_hash="h")
    session = FakeAsyncSession(rows={(KnowledgeFact, "old"): row}, default_result=FakeResult(rowcount=1))
    monkeypatch.setattr(fact_store, "get_async_session_factory", lambda: lambda: session)
    monkeypatch.setattr(fact_store, "_note_for_embedding_switch", AsyncMock())
    return session


def _noted() -> dict:
    return {ident: entry["change"] for (_kind, ident), entry in change_events._pending.items()}


async def test_each_committed_fact_write_is_noted(stored) -> None:
    await fact_store.persist_fact("new", "text", dict(_PRIVATE))
    await fact_store.update_fact("old", None, dict(_PRIVATE))

    assert _noted() == {"new": "added", "old": "updated"}

    await fact_store.delete_fact("old")

    assert _noted()["old"] == "removed"


async def test_a_write_that_changes_nothing_is_not_noted(stored) -> None:
    await fact_store.persist_fact("old", "text", dict(_PRIVATE), only_if_new=True)
    await fact_store.update_fact("missing", "text", dict(_PRIVATE))

    assert _noted() == {}


async def test_another_users_private_fact_is_not_delivered(sockets) -> None:
    change_events.note_fact_change("secret", "added", None, _PRIVATE)
    await sockets.deliver()

    assert sockets.alice.ids() == ["secret"]
    assert sockets.admin.ids() == ["secret"]
    assert sockets.bob.messages == []


async def test_a_public_fact_reaches_everyone_without_the_private_one_beside_it(sockets) -> None:
    change_events.note_fact_change("secret", "added", None, _PRIVATE)
    change_events.note_fact_change("shared", "added", None, _PUBLIC)
    await sockets.deliver()

    assert sockets.bob.ids() == ["shared"]
    [message] = sockets.bob.messages
    assert "event_id" not in message, "a gap in event numbers would count what bob was not told"
    assert set(message["payload"]) == {"changes", "more"}, "the audiences name people and teams"


async def test_a_reader_who_loses_a_fact_is_told_so_once(sockets) -> None:
    change_events.note_fact_change("was-public", "updated", _PUBLIC, _PRIVATE)
    await sockets.deliver()
    change_events.note_fact_change("was-public", "updated", _PRIVATE, _PRIVATE)
    await sockets.deliver()

    assert sockets.bob.ids() == ["was-public"]
    assert sockets.alice.ids() == ["was-public", "was-public"]


async def test_a_socket_with_no_signed_in_user_is_sent_nothing(sockets) -> None:
    nobody = _Socket(None)
    await sockets.manager.subscribe(nobody, _CHANNEL)
    change_events.note_fact_change("shared", "added", None, _PUBLIC)
    await sockets.deliver()

    assert nobody.messages == []


async def test_memory_graph_changes_reach_administrators_only(sockets) -> None:
    change_events.note_graph_change("entity", "e1", "added")
    await sockets.deliver()

    assert sockets.admin.ids() == ["e1"]
    assert sockets.alice.messages == [] and sockets.bob.messages == []


async def test_entity_and_relation_writes_are_noted() -> None:
    redis = MagicMock()
    redis.json.return_value.set = AsyncMock()
    redis.json.return_value.arrappend = AsyncMock()
    redis.exists = AsyncMock(return_value=True)
    graph = SimpleNamespace(redis_client=redis, knowledge_base=None)

    await EntityOperationsMixin._store_entity_in_redis(graph, "e1", {})
    await RelationOperationsMixin._store_outgoing_relation(graph, "e1", {"to": "e2", "type": "related_to"})

    assert _noted() == {"e1": "added", "e1|related_to|e2": "added"}


async def test_a_relation_between_facts_needs_both_to_be_readable(sockets, monkeypatch) -> None:
    rows = {"open": {"metadata": _PUBLIC}, "closed": {"metadata": _PRIVATE}}
    monkeypatch.setattr(fact_store, "load_fact", AsyncMock(side_effect=rows.get))

    change_events.note_fact_relation_change("open", "related_to", "closed", "added")
    await sockets.deliver()

    assert sockets.alice.ids() == ["open|related_to|closed"]
    assert sockets.bob.messages == []


async def test_a_control_frame_reaches_the_socket_unfiltered(sockets) -> None:
    resync = {"type": "resync", "channel": _CHANNEL, "reason": "relay_interrupted"}
    await lem._send_checked(sockets.bob, resync)

    assert sockets.bob.messages == [resync]


@pytest.mark.parametrize("damaged", [["not", "a", "dict"], "text", 7])
async def test_a_row_with_damaged_metadata_can_be_deleted(stored, damaged) -> None:
    stored.rows[(KnowledgeFact, "old")].metadata_json = damaged

    assert await fact_store.delete_fact("old") is True
    assert _noted() == {"old": "removed"}


async def test_many_writes_make_one_event(published, monkeypatch) -> None:
    monkeypatch.setattr(change_events, "MAX_LISTED_CHANGES", 3)
    for number in range(50):
        change_events.note_fact_change(f"f{number}", "added", None, _PRIVATE)
    await change_events.flush()

    published.assert_awaited_once()
    [group] = published.await_args.args[2]["groups"]
    assert len(group["changes"]) == 3 and group["more"] is True


async def test_an_event_carries_ids_and_no_text(published, stored) -> None:
    await fact_store.persist_fact("new", "the secret text", {**_PRIVATE, "title": "secret title"})
    await change_events.flush()

    channel, event_type, payload = published.await_args.args
    assert (channel, event_type) == (_CHANNEL, "knowledge_changed")
    assert "secret" not in str(payload)


async def test_a_failed_publish_does_not_fail_the_write(monkeypatch, stored) -> None:
    publish = AsyncMock(side_effect=ConnectionError("down"))
    monkeypatch.setattr("events.bus.publish_event", publish)

    assert await fact_store.persist_fact("new", "text", dict(_PRIVATE)) is True
    await change_events.flush()

    publish.assert_awaited_once()


@pytest.mark.parametrize("channel, allowed", [(_CHANNEL, True), ("knowledge:bob", False)])
async def test_only_the_one_knowledge_channel_can_be_subscribed(channel, allowed) -> None:
    assert await _authorize_channel(channel, _ALICE) is allowed
