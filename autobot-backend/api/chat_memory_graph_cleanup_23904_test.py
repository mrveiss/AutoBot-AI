# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Deleting a chat removes its facts from the memory graph (#23904).

Entities are written by the real graph and the real extraction task and removed through the
real delete route; only Redis is in memory. A chat's own conversation entity is written with
``create_entity`` and the canonical type: the lower-case types the chat writers pass today are
refused by the graph (#13805).
"""

import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

import api.chat_memory_cleanup as cleanup
from api import chat_memory_cleanup_test as memory_world
from api import chat_sessions
from api.chat_activity_store import _store_single_activity
from api.schemas_chat import ActivityCreate
from autobot_memory_graph import AutoBotMemoryGraph, entity_upsert
from autobot_memory_graph.chat_scripts import RELEASE_ENTITY_LUA
from autobot_memory_graph.owner_scope import OwnerScope
from chat_history import conversation_tombstone
from tasks.memory_tasks import _async_update_graph
from testkit.fake_memory_graph_redis import FakeGraphRedis

ALICE, BOB = "alice-id", "bob-id"
OTHER, SID, _delete = memory_world.OTHER, memory_world.SID, memory_world._delete
world = memory_world.world  # the stored chats and memory stores of the #23894 tests


@pytest.fixture
def graph(monkeypatch) -> AutoBotMemoryGraph:
    built = AutoBotMemoryGraph()
    built.redis_client = FakeGraphRedis()
    built._initialized = True
    monkeypatch.setattr(cleanup, "_graph", built)
    monkeypatch.setattr("autobot_memory_graph.AutoBotMemoryGraph", lambda: built)
    return built


async def _chat(world, session_id: str) -> None:
    await world.manager.save_session(
        session_id, messages=[{"sender": "user", "text": "hi", "timestamp": "t"}], metadata={"user_id": ALICE}
    )


async def _extract(session_id: str, *names: str, relations=()) -> dict:
    """What the queued extraction task writes for one turn."""
    entities = [{"name": name, "type": "TASK", "properties": {"seen": session_id[:4]}} for name in names]
    edges = [{"source": a, "target": b, "relation_type": "related_to"} for a, b in relations]
    return await _async_update_graph(session_id, entities, edges, ALICE)


async def _made(graph, name: str, *, owner: str = ALICE, kind: str = "TASK", metadata=None) -> dict:
    return await graph.create_entity(kind, name, ["o"], metadata, owner=OwnerScope.for_user(owner))


def _entities(graph) -> dict:
    docs = graph.redis_client.docs.items()
    return {(d["owner_user_id"], d["name"]): d for key, d in docs if key.startswith("memory:entity:")}


def _relations(graph) -> set:
    """Every stored relation as (direction, node name or id, other end)."""
    names = {d["id"]: d["name"] for d in _entities(graph).values()}
    found = set()
    for key, doc in graph.redis_client.docs.items():
        if key.startswith("memory:relations:"):
            direction, node = key.split(":")[2:]
            for rel in doc["relations"]:
                other = rel["to" if direction == "out" else "from"]
                found.add((direction, names.get(node, node), names.get(other, other)))
    return found


@pytest.mark.asyncio
async def test_what_one_chat_wrote_goes_and_a_shared_entity_stays_without_it(world, graph):
    await _chat(world, SID)
    await _extract(SID, "Mine", "Shared")
    await _extract(OTHER, "Shared")

    data = await _delete(SID)

    left = _entities(graph)
    assert set(left) == {(ALICE, "Shared")}
    assert left[ALICE, "Shared"]["metadata"]["writer_chats"] == [OTHER]
    assert left[ALICE, "Shared"]["metadata"]["session_id"] == OTHER
    assert data["memory_cleanup"]["graph_facts_deleted"] == 1
    assert data["memory_cleanup"]["graph_facts_error"] is None


@pytest.mark.asyncio
async def test_the_last_chat_of_a_shared_entity_takes_it(world, graph):
    await _chat(world, SID)
    await _chat(world, OTHER)
    await _extract(SID, "Shared")
    await _extract(OTHER, "Shared")

    await _delete(SID)
    await _delete(OTHER)

    assert _entities(graph) == {}


@pytest.mark.asyncio
async def test_another_owner_s_entity_with_the_same_name_is_untouched(world, graph):
    await _chat(world, SID)
    await _extract(SID, "Project")
    theirs = await _made(graph, "Project", owner=BOB, metadata={"session_id": SID, "writer_chats": [SID]})

    await _delete(SID)

    assert set(_entities(graph)) == {(BOB, "Project")}
    assert _entities(graph)[BOB, "Project"] == theirs


@pytest.mark.asyncio
async def test_what_a_person_made_or_edited_is_never_removed(world, graph):
    await _chat(world, SID)
    await _made(graph, "By hand")
    await _extract(SID, "Edited")
    await graph.add_observations("Edited", ["a person wrote this"])
    await _made(graph, "Mine before")
    await _extract(SID, "Mine before")

    await _delete(SID)

    assert {name for _owner, name in _entities(graph)} == {"By hand", "Edited", "Mine before"}


@pytest.mark.asyncio
async def test_an_older_entity_stays_unless_it_is_the_chat_s_own_record(world, graph):
    await _chat(world, SID)
    await _made(graph, "Old fact", metadata={"session_id": SID})
    await _made(graph, "Conversation 6a1d0b6f", kind="CONVERSATION", metadata={"session_id": SID})

    await _delete(SID)

    assert set(_entities(graph)) == {(ALICE, "Old fact")}
    assert _entities(graph)[ALICE, "Old fact"]["metadata"]["session_id"] is None


@pytest.mark.asyncio
async def test_no_relation_index_or_graph_node_is_left_behind(world, graph):
    await _chat(world, SID)
    await _extract(OTHER, "Kept", "Also kept")
    await _extract(SID, "Kept", "Also kept", "Mine", relations=[("Kept", "Mine"), ("Kept", "Also kept")])
    await _extract(OTHER, "Kept", "Also kept", relations=[("Also kept", "Kept")])
    mine = _entities(graph)[ALICE, "Mine"]["id"]

    await _delete(SID)

    assert _relations(graph) == {("out", "Also kept", "Kept"), ("in", "Kept", "Also kept")}
    store = graph.redis_client
    assert not [key for key in (*store.docs, *store.hashes) if mine in key]
    assert not [value for value in store.strings.values() if value == mine]
    edges = [edge for key, edge in store.hashes.items() if key.startswith("pg:edge:")]
    assert [edge["session_id"] for edge in edges] == [OTHER]


@pytest.mark.asyncio
async def test_a_graph_that_fails_keeps_the_chat_and_the_retry_finishes(world, graph):
    await _chat(world, SID)
    await _extract(SID, "Mine")
    graph.redis_client.failing = lambda command, _key: command == "delete"

    with pytest.raises(HTTPException) as refused:
        await _delete(SID)

    assert refused.value.status_code == 503 and "memory graph facts" in refused.value.detail
    assert "graph store down" not in refused.value.detail
    assert (world.chats / f"{SID}_chat.json").exists()

    graph.redis_client.failing = None
    await _delete(SID)

    assert _entities(graph) == {}


@pytest.mark.asyncio
async def test_an_extraction_after_the_delete_writes_nothing(world, graph):
    world.tombstones.add(conversation_tombstone.tombstone_key(SID))  # what delete_session writes

    result = await _extract(SID, "Late")

    assert result["status"] == "skipped" and _entities(graph) == {}


@pytest.mark.asyncio
async def test_an_extraction_that_raced_the_delete_takes_its_facts_back(world, graph, monkeypatch):
    monkeypatch.setattr(conversation_tombstone, "chat_was_deleted", AsyncMock(side_effect=[False, True]))

    await _extract(SID, "Late")

    assert _entities(graph) == {}


@pytest.mark.asyncio
async def test_a_late_activity_takes_itself_back(world, graph, monkeypatch):
    world.tombstones.add(conversation_tombstone.tombstone_key(SID))
    entity = await _made(graph, "Activity", kind="CONVERSATION", metadata={"session_id": SID})
    monkeypatch.setattr(graph, "create_activity_entity", AsyncMock(return_value=entity))
    activity = ActivityCreate(activity_id="a", type="terminal", user_id="x", content="ls", timestamp="t")

    await _store_single_activity(graph, SID, activity, ALICE)

    assert _entities(graph) == {}


def _adjacency(graph) -> list:
    """Every member of every adjacency set, at either end."""
    store = graph.redis_client
    found = [*store.sets.items(), *store.sorted_sets.items()]
    return [member for key, members in found if key.startswith("pg:adj:") for member in members]


def _dangling_edges(graph) -> list:
    """Adjacency members, at either end, that name an edge with no hash."""
    return [m for m in _adjacency(graph) if f"pg:edge:{m.split(chr(0))[-1]}" not in graph.redis_client.hashes]


@pytest.mark.asyncio
async def test_a_chat_that_writes_between_the_read_and_the_decision_keeps_the_entity(world, graph):
    await _chat(world, SID)
    await _extract(SID, "Mine")
    graph.redis_client.before[RELEASE_ENTITY_LUA] = lambda: _extract(OTHER, "Mine")

    await _delete(SID)

    assert _entities(graph)[ALICE, "Mine"]["metadata"]["writer_chats"] == [OTHER]


@pytest.mark.asyncio
async def test_a_chat_that_writes_after_the_decision_gets_an_entity_of_its_own(world, graph):
    await _chat(world, SID)
    await _extract(SID, "Mine")
    claimed = _entities(graph)[ALICE, "Mine"]["id"]
    graph.redis_client.after[RELEASE_ENTITY_LUA] = lambda: _extract(OTHER, "Mine")

    await _delete(SID)

    left = _entities(graph)[ALICE, "Mine"]
    assert left["id"] != claimed and left["metadata"]["writer_chats"] == [OTHER]
    assert graph.redis_client.strings[entity_upsert.name_index_key("Mine")] == left["id"]
    assert f"memory:entity:{claimed}" not in graph.redis_client.docs


@pytest.mark.asyncio
async def test_two_chats_that_share_an_entity_and_are_deleted_together_take_it(world, graph):
    await _chat(world, SID)
    await _extract(SID, "Shared")
    await _extract(OTHER, "Shared")
    graph.redis_client.before[RELEASE_ENTITY_LUA] = lambda: graph.forget_chat(OTHER, [ALICE])

    await _delete(SID)

    assert _entities(graph) == {}


@pytest.mark.asyncio
async def test_a_retry_finishes_a_delete_that_failed_part_way(world, graph):
    await _chat(world, SID)
    await _extract(SID, "Mine", "Also mine", relations=[("Mine", "Also mine")])
    store = graph.redis_client
    store.failing = lambda command, key: command == "delete" and key.startswith("pg:node:")

    with pytest.raises(HTTPException):
        await _delete(SID)

    assert _adjacency(graph) == [], "the edges had gone"
    assert [key for key in store.hashes if key.startswith("pg:node:")], "and a node had not"
    store.failing = None
    await _delete(SID)

    assert _entities(graph) == {} and _relations(graph) == set()
    assert not [key for key in store.hashes if key.startswith(("pg:node:", "pg:edge:"))]
    assert _adjacency(graph) == []


@pytest.mark.asyncio
async def test_a_removed_entity_leaves_no_edge_id_at_the_other_end(world, graph):
    await _chat(world, SID)
    await _extract(OTHER, "Kept")
    await _extract(SID, "Mine")
    await graph.create_relation("Mine", "Kept", "related_to")
    await graph.create_relation("Kept", "Mine", "related_to", chat_id=OTHER)
    mine = _entities(graph)[ALICE, "Mine"]

    await graph.remove_owned_entity(mine, [ALICE])

    assert _dangling_edges(graph) == [] and _relations(graph) == set()


@pytest.mark.asyncio
async def test_a_chat_that_only_linked_two_entities_keeps_its_link(world, graph):
    await _chat(world, SID)
    await _extract(SID, "A", "B")
    await _extract(OTHER, relations=[("A", "B")])

    await _delete(SID)

    assert {name for _owner, name in _entities(graph)} == {"A", "B"}
    assert _relations(graph) == {("out", "A", "B"), ("in", "B", "A")}


@pytest.mark.asyncio
async def test_a_hand_made_relation_or_a_hand_invalidation_keeps_the_entity(world, graph):
    await _chat(world, SID)
    await _extract(SID, "A", "B", "Ended")
    await graph.create_relation("A", "B", "related_to", metadata={"session_id": SID})
    await graph.invalidate_entity(_entities(graph)[ALICE, "Ended"]["id"])

    await _delete(SID)

    assert {name for _owner, name in _entities(graph)} == {"A", "B", "Ended"}
    assert _relations(graph) == {("out", "A", "B"), ("in", "B", "A")}


@pytest.mark.asyncio
async def test_a_chat_s_relation_from_an_entity_it_does_not_own_goes_and_the_entity_stays(world, graph):
    await _chat(world, SID)
    await _made(graph, "Theirs", owner=BOB)
    await _made(graph, "Also theirs", owner=BOB)
    await graph.create_relation("Theirs", "Also theirs", "related_to")
    await _extract(SID, "Mine")
    await graph.create_relation("Theirs", "Mine", "related_to", chat_id=SID)

    await _delete(SID)

    assert {name for _owner, name in _entities(graph)} == {"Theirs", "Also theirs"}
    assert _relations(graph) == {("out", "Theirs", "Also theirs"), ("in", "Also theirs", "Theirs")}
    assert _dangling_edges(graph) == []


@pytest.mark.asyncio
async def test_another_owner_s_relations_are_left_alone(world, graph):
    theirs = await _made(graph, "Theirs", owner=BOB)
    await _made(graph, "Also theirs", owner=BOB)
    await graph.create_relation("Theirs", "Also theirs", "related_to")
    before = json.dumps(graph.redis_client.docs, sort_keys=True)

    await graph.forget_chat(theirs["id"], [ALICE])

    assert json.dumps(graph.redis_client.docs, sort_keys=True) == before


@pytest.mark.parametrize("owners", [[ALICE], []], ids=["another owner", "no recorded owner"])
@pytest.mark.asyncio
async def test_a_relation_between_another_owner_s_entities_is_left_alone_and_reported(world, graph, owners):
    theirs = [await _made(graph, name, owner=BOB) for name in ("Theirs", "Also theirs")]
    await graph.create_relation("Theirs", "Also theirs", "related_to", chat_id=SID)
    before = (_relations(graph), _adjacency(graph))

    removed, kept = await graph.forget_chat(SID, owners)

    assert (removed, kept) == (0, {entity["id"] for entity in theirs})
    assert (_relations(graph), _adjacency(graph)) == before


@pytest.mark.asyncio
async def test_only_this_owner_s_relations_go_from_an_entity_with_both(world, graph):
    for name, owner in (("Theirs", BOB), ("Also theirs", BOB), ("Mine before", ALICE)):
        await _made(graph, name, owner=owner)
    await graph.create_relation("Theirs", "Also theirs", "related_to", chat_id=SID)
    await graph.create_relation("Theirs", "Mine before", "related_to", chat_id=SID)

    await graph.forget_chat(SID, [ALICE])

    assert _relations(graph) == {("out", "Theirs", "Also theirs"), ("in", "Also theirs", "Theirs")}
    assert _dangling_edges(graph) == [] and len(_adjacency(graph)) == 4  # one edge: two entries at each end


@pytest.mark.asyncio
async def test_a_link_made_with_the_chat_as_a_node_goes(world, graph):
    mine = await _made(graph, "Mine")
    theirs = await _made(graph, "Theirs", owner=BOB)
    docs = graph.redis_client.docs
    docs[f"memory:relations:out:{SID}"] = {"relations": [{"to": mine["id"]}, {"to": theirs["id"]}]}
    for entity in (mine, theirs):
        docs[f"memory:relations:in:{entity['id']}"] = {"relations": [{"from": SID}]}

    await graph.forget_chat(SID, [ALICE])

    assert docs[f"memory:relations:out:{SID}"]["relations"] == [{"to": theirs["id"]}]
    assert docs[f"memory:relations:in:{mine['id']}"]["relations"] == []
    assert docs[f"memory:relations:in:{theirs['id']}"]["relations"] == [{"from": SID}]


@pytest.mark.asyncio
async def test_observations_go_to_the_entity_the_claim_returned(world, graph):
    theirs = await _made(graph, "Project", owner=BOB)
    mine = await _made(graph, "Project")
    graph.redis_client.strings[entity_upsert.name_index_key("Project")] = mine["id"]

    await _extract(SID, "Project")

    assert graph.redis_client.docs[f"memory:entity:{theirs['id']}"] == theirs
    assert len(graph.redis_client.docs[f"memory:entity:{mine['id']}"]["observations"]) == 2


@pytest.mark.asyncio
async def test_writers_that_are_not_a_list_count_as_shared(world, graph):
    await _made(graph, "Odd", kind="CONVERSATION", metadata={"session_id": SID, "writer_chats": SID})

    removed, kept = await graph.forget_chat(SID, [ALICE])

    assert removed == 0 and len(kept) == 1
    assert set(_entities(graph)) == {(ALICE, "Odd")}


@pytest.mark.parametrize("recorded", [{"username": "alice"}, {}, {"user_id": BOB}])
@pytest.mark.asyncio
async def test_facts_the_recorded_owner_does_not_match_are_reported_as_kept(world, graph, recorded):
    await world.manager.save_session(
        SID, messages=[{"sender": "user", "text": "hi", "timestamp": "t"}], metadata=recorded
    )
    await _extract(SID, "Written by a sender")

    response = await chat_sessions.delete_session.__wrapped__(
        SID,
        MagicMock(),
        ownership={"authorized": True, "reason": "owner_match"},
        file_action="delete",
        file_options=None,
    )
    body = json.loads(response.body)

    assert set(_entities(graph)) == {(ALICE, "Written by a sender")}
    assert body["data"]["memory_cleanup"]["graph_facts_kept"] == 1
    assert body["message"] == cleanup.kept_facts_notice(body["data"]["memory_cleanup"])
    assert "were kept (1)" in body["message"]


@pytest.mark.asyncio
async def test_a_chat_whose_owner_cannot_be_read_gives_up_no_graph_fact(world, graph, monkeypatch):
    await _chat(world, SID)
    await _extract(SID, "Mine")
    monkeypatch.setattr(world.manager, "_stored_metadata", AsyncMock(side_effect=ValueError("a broken file")))

    purge = await cleanup.purge_memory_before_delete(world.manager, SID)

    assert set(_entities(graph)) == {(ALICE, "Mine")}
    assert (purge.result["graph_facts_kept"], purge.result["graph_facts_error"]) == (1, None)


@pytest.mark.asyncio
async def test_a_take_back_that_fails_fails_the_task(world, graph, monkeypatch):
    monkeypatch.setattr(conversation_tombstone, "chat_was_deleted", AsyncMock(side_effect=[False, True]))
    graph.redis_client.failing = lambda command, _key: command == "delete"

    with pytest.raises(ConnectionError):
        await _extract(SID, "Late")


@pytest.mark.asyncio
async def test_a_graph_without_a_store_connection_is_not_kept(monkeypatch):
    unusable = MagicMock(initialize=AsyncMock(), redis_client=None)
    monkeypatch.setattr(cleanup, "_graph", None)
    monkeypatch.setattr("autobot_memory_graph.AutoBotMemoryGraph", lambda: unusable)

    with pytest.raises(ConnectionError):
        await cleanup._chat_graph()

    assert cleanup._graph is None
