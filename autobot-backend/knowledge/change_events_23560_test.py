# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The knowledge-change event: noted where a write commits, sent only to those who may read it (#23560)."""

import asyncio
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call

import pytest
from starlette.websockets import WebSocketState

import live_event_manager as lem
from api.live_events import _authorize_channel, _principal_without_sign_in
from autobot_memory_graph.entities import EntityOperationsMixin
from autobot_memory_graph.relations import RelationOperationsMixin
from autobot_shared.eventually import eventually
from autobot_shared.ssot_config import config
from initialization import lifespan_shutdown
from knowledge import change_events, fact_store, tenant_groups
from models.knowledge_fact import KnowledgeFact
from services import kb_wipe_action
from services.mcp_admin_access import current_role_of
from services.workflow_automation import command_step
from testkit.fake_async_session import FakeAsyncSession, FakeResult

_CHANNEL = change_events.KNOWLEDGE_CHANGES_CHANNEL
_ALICE = {"username": "alice", "user_id": "alice", "role": "user"}
_BOB = {"username": "bob", "user_id": "bob", "role": "user"}
_ADMIN = {"username": "root", "user_id": "root", "role": "admin"}
_PRIVATE = {"owner_id": "alice", "visibility": "private"}
_PUBLIC = {"owner_id": "alice", "visibility": "system"}
_QUARANTINED = {**_PUBLIC, "collection": config.research_quarantine_collection}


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
    change_events._unlisted = False
    yield
    change_events._pending.clear()
    change_events._unlisted = False
    if change_events._flush_timer is not None:
        change_events._flush_timer.cancel()
        change_events._flush_timer = None


@pytest.fixture(autouse=True)
def account_roles(monkeypatch) -> dict:
    """The role each account holds now: as it signed in, unless a test changes it."""
    roles = {user["user_id"]: user["role"] for user in (_ALICE, _BOB, _ADMIN)}
    monkeypatch.setattr("services.mcp_admin_access.current_role_of", AsyncMock(side_effect=roles.get))
    monkeypatch.setattr("auth_middleware.get_auth_middleware", lambda: SimpleNamespace(enable_auth=True))
    return roles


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
    manager.relay.redis = AsyncMock(return_value=None)  # this process only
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
    assert await lem._cut_for_reader(sockets.bob, resync) == resync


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


async def test_stopping_publishes_what_waits_and_ends_the_window(published) -> None:
    change_events.note_fact_change("f1", "added", None, _PUBLIC)
    timer = change_events._flush_timer

    await change_events.stop_change_events()

    published.assert_awaited_once()
    assert timer.cancelled() and change_events._flush_timer is None and change_events._pending == {}


async def test_stopping_ends_a_publish_under_way_and_tells_what_it_took(monkeypatch) -> None:
    monkeypatch.setattr(change_events, "COALESCE_SECONDS", 0.0)
    told, started = [], asyncio.Event()

    async def publish(_channel, _event_type, payload):
        told.append(payload)
        if len(told) == 1:
            started.set()
            await asyncio.Event().wait()

    monkeypatch.setattr("events.bus.publish_event", publish)
    change_events.note_fact_change("f1", "added", None, _PUBLIC)
    await started.wait()

    await change_events.stop_change_events()

    assert told[1] == told[0] and change_events._flush_task is None


async def test_a_note_opens_one_window_and_starts_no_task(published) -> None:
    tasks = asyncio.all_tasks()
    change_events.note_fact_change("f1", "added", None, _PUBLIC)
    timer = change_events._flush_timer
    change_events.note_fact_change("f2", "added", None, _PUBLIC)

    assert change_events._flush_timer is timer and asyncio.all_tasks() == tasks


async def test_what_is_noted_during_a_publish_goes_out_with_the_next_window(monkeypatch) -> None:
    monkeypatch.setattr(change_events, "COALESCE_SECONDS", 0.0)
    told = []

    async def publish(_channel, _event_type, payload):
        told.append([change["id"] for group in payload["groups"] for change in group["changes"]])
        if len(told) == 1:
            change_events.note_fact_change("f2", "added", None, _PUBLIC)
            await asyncio.sleep(0)

    monkeypatch.setattr("events.bus.publish_event", publish)
    change_events.note_fact_change("f1", "added", None, _PUBLIC)

    await eventually(lambda: len(told) == 2 and change_events._flush_task.done())

    assert told == [["f1"], ["f2"]]


async def test_app_shutdown_delivers_a_change_still_waiting(sockets, monkeypatch) -> None:
    monkeypatch.setattr(lem, "get_live_event_manager", lambda: sockets.manager)
    report = MagicMock()
    change_events.note_fact_change("f1", "added", None, _PUBLIC)

    await lifespan_shutdown.stop_event_client_senders(report)

    assert sockets.bob.ids() == ["f1"]
    report.failed.assert_not_called()


async def test_app_shutdown_stops_the_writers_when_the_change_events_cannot_be_stopped(sockets, monkeypatch) -> None:
    report, stop = MagicMock(), AsyncMock(side_effect=RuntimeError("down"))
    monkeypatch.setattr(lem, "get_live_event_manager", lambda: sockets.manager)
    monkeypatch.setattr(change_events, "stop_change_events", stop)

    await lifespan_shutdown.stop_event_client_senders(report)

    stop.assert_awaited_once()
    assert sockets.manager._senders == {}
    report.failed.assert_not_called()


async def test_a_knowledge_change_is_never_recorded_for_replay(sockets) -> None:
    sockets.manager.relay.publish_event = AsyncMock(return_value=None)

    await sockets.manager.publish(_CHANNEL, change_events.KNOWLEDGE_CHANGED, {"groups": []}, durable=True)

    assert sockets.manager.relay.publish_event.await_args.args[2] is False


async def test_a_publish_cut_short_keeps_what_it_took(monkeypatch) -> None:
    monkeypatch.setattr("events.bus.publish_event", AsyncMock(side_effect=asyncio.CancelledError))
    change_events.note_fact_change("f1", "added", None, _PUBLIC)

    with pytest.raises(asyncio.CancelledError):
        await change_events.flush()

    assert _noted() == {"f1": "added"}


@pytest.mark.parametrize("notes, listed, more", [(2, 2, False), (5, 2, True)], ids=["within", "past"])
async def test_past_the_bound_the_event_says_there_is_more(sockets, monkeypatch, notes, listed, more) -> None:
    monkeypatch.setattr(change_events, "MAX_PENDING_CHANGES", 2)
    for number in range(notes):
        change_events.note_fact_change(f"f{number}", "added", None, _PUBLIC)
    assert len(change_events._pending) == listed

    await sockets.deliver()

    [message] = sockets.bob.messages
    assert len(sockets.bob.ids()) == listed and message["payload"]["more"] is more


@pytest.mark.parametrize(
    "before, after, told",
    [
        (None, _QUARANTINED, False),
        (_QUARANTINED, None, False),
        (_QUARANTINED, _QUARANTINED, False),
        (_QUARANTINED, _PUBLIC, True),
        (_PUBLIC, _QUARANTINED, True),
    ],
    ids=["added", "removed", "edited", "released", "withdrawn"],
)
async def test_a_quarantined_version_is_told_to_nobody(sockets, before, after, told) -> None:
    change_events.note_fact_change("q1", "updated", before, after)
    await sockets.deliver()

    for socket in (sockets.alice, sockets.bob, sockets.admin):
        assert socket.ids() == (["q1"] if told else [])


async def test_a_relation_to_a_quarantined_fact_is_told_to_nobody(sockets, monkeypatch) -> None:
    rows = {"open": {"metadata": _PUBLIC}, "held": {"metadata": _QUARANTINED}}
    monkeypatch.setattr(fact_store, "load_fact", AsyncMock(side_effect=rows.get))

    change_events.note_fact_relation_change("open", "related_to", "held", "added")
    await sockets.deliver()

    assert sockets.admin.messages == [] and sockets.alice.messages == []


@pytest.mark.parametrize("sign_in", [True, False], ids=["on", "off"])
def test_a_socket_without_an_account_has_the_principal_of_the_sign_in_layer(monkeypatch, sign_in) -> None:
    socket, answer = object(), MagicMock(return_value=_ADMIN)
    layer = SimpleNamespace(enable_auth=sign_in, get_user_from_request=answer)
    monkeypatch.setattr("auth_middleware.get_auth_middleware", lambda: layer)

    assert _principal_without_sign_in(socket) == (None if sign_in else _ADMIN)
    assert answer.call_args_list == ([] if sign_in else [call(socket)])


@pytest.mark.parametrize("role_now, ids", [("admin", ["e1"]), ("user", []), (None, [])])
async def test_the_role_is_read_again_for_an_administrators_socket(sockets, account_roles, role_now, ids) -> None:
    account_roles["root"] = role_now
    change_events.note_graph_change("entity", "e1", "added")

    await sockets.deliver()

    assert sockets.admin.ids() == ids


@pytest.mark.parametrize("active, told", [(True, True), (False, False)], ids=["active", "deactivated"])
async def test_a_deactivated_administrators_open_socket_loses_what_is_for_administrators(
    sockets, monkeypatch, active, told
) -> None:
    @asynccontextmanager
    async def session():
        yield object()

    account = SimpleNamespace(is_active=active, deleted_at=None, is_platform_admin=True)
    monkeypatch.setattr("services.mcp_admin_access.current_role_of", current_role_of)  # the real lookup
    monkeypatch.setattr(command_step, "db_session_context", session)
    monkeypatch.setattr(command_step.UserService, "get_user", AsyncMock(return_value=account))
    user_id = str(uuid.uuid4())
    admin = _Socket({"username": "gone", "user_id": user_id, "role": "admin"})
    await sockets.manager.subscribe(admin, _CHANNEL)
    change_events.note_graph_change("entity", "e1", "added")
    change_events.note_fact_change("theirs", "added", None, _PRIVATE)

    await sockets.deliver()

    assert sorted(admin.ids()) == (["e1", "theirs"] if told else [])


async def test_a_note_made_during_a_publish_cut_short_is_merged_with_what_was_taken(monkeypatch) -> None:
    async def noted_again_then_cut(*_args, **_kwargs):
        change_events.note_fact_change("f1", "updated", None, _PRIVATE)
        raise asyncio.CancelledError

    monkeypatch.setattr("events.bus.publish_event", noted_again_then_cut)
    change_events.note_fact_change("f1", "added", None, _PUBLIC)

    with pytest.raises(asyncio.CancelledError):
        await change_events.flush()

    assert _noted() == {"f1": "added"}
    assert len(change_events._pending[("fact", "f1")]["scopes"]) == 2


async def test_unknown_teams_skip_the_event_for_that_reader_only(sockets, monkeypatch) -> None:
    lookup = AsyncMock(side_effect=lambda user_id, _org: None if user_id == "bob" else [])
    monkeypatch.setattr(tenant_groups, "team_ids_of", lookup)
    change_events.note_fact_change("shared", "added", None, _PUBLIC)
    change_events.note_fact_change("mine", "added", None, _PRIVATE)

    await sockets.deliver()

    assert sockets.bob.messages == []
    assert sorted(sockets.alice.ids()) == ["mine", "shared"]
    assert lookup.await_count == 3, "once for each reader, whatever the number of audiences"


async def test_a_lookup_that_does_not_answer_keeps_the_socket(sockets, monkeypatch) -> None:
    async def never(_user_id, _org_id):
        await asyncio.Event().wait()

    monkeypatch.setattr(tenant_groups, "team_ids_of", never)
    monkeypatch.setattr("events.client_sender.CLIENT_SEND_TIMEOUT_S", 0.05)
    resync = {"type": "resync", "channel": _CHANNEL, "reason": "relay_interrupted"}
    change_events.note_fact_change("shared", "added", None, _PUBLIC)
    await change_events.flush()
    sockets.manager._senders[id(sockets.bob)].enqueue(resync)

    await eventually(lambda: sockets.bob.messages == [resync])
    assert id(sockets.bob) in sockets.manager._senders


async def test_a_wipe_tells_every_reader_there_is_more_and_lists_nothing(sockets, monkeypatch) -> None:
    monkeypatch.setattr(kb_wipe_action, "execute_redis", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(kb_wipe_action, "clear_chroma", AsyncMock())
    await sockets.deliver()
    assert sockets.bob.messages == []

    await kb_wipe_action._wipe(MagicMock(), {"redis": [], "collections": []}, False)
    await sockets.deliver()

    [message] = sockets.bob.messages
    assert message["payload"] == {"changes": [], "more": True}
