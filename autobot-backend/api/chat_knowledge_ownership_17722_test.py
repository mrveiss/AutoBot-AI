# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every chat-knowledge route acts only on the caller's own chat (#17722, #19581).

The router, the ownership validator and the knowledge manager's own methods are real; who is signed in, the stored
chats, the share table and the knowledge base are scripted.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, create_autospec

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.chat_knowledge import router
from api.chat_knowledge_manager import MANAGER_STATE_KEY, ChatKnowledgeContext, ChatKnowledgeManager
from api.user_management.dependencies import get_current_user
from knowledge.ownership import KnowledgeOwnership
from knowledge_base import KnowledgeBase
from security.session_company import require_session_company
from security.session_ownership import SessionOwnershipValidator

PREFIX = "/api/chat-knowledge"
ALICE, BOB = "alices-chat", "bobs-chat"
NEW = "not-stored-yet"
#: Routes that name no chat. Both are admin-only.
NO_CHAT_ROUTES = {("get", "/context-orphans"), ("delete", "/context-orphans")}


def _json(chat: str, **fields) -> dict:
    return {"json": {"chat_id": chat, **fields}}


#: (method, path) -> the request that names *chat*; ``storage`` is the chat-knowledge folder.
CHAT_ROUTES = {
    ("post", "/context/create"): lambda chat, storage: _json(chat),
    ("post", "/files/associate"): lambda chat, storage: _json(
        chat, file_path=f"{storage}/{chat}_notes.txt", association_type="upload"
    ),
    ("post", "/files/upload/{chat_id}"): lambda chat, storage: {
        "files": {"file": ("notes.txt", b"text", "text/plain")},
        "data": {"association_type": "upload"},
    },
    ("post", "/knowledge/add_temporary"): lambda chat, storage: _json(chat, content="a note"),
    ("get", "/knowledge/pending/{chat_id}"): lambda chat, storage: {},
    ("post", "/knowledge/decide"): lambda chat, storage: _json(chat, knowledge_id="k", decision="keep_temporary"),
    ("post", "/compile"): lambda chat, storage: _json(chat),
    ("post", "/search"): lambda chat, storage: _json(chat, query="note"),
    ("get", "/context/{chat_id}"): lambda chat, storage: {},
    ("delete", "/context/{chat_id}"): lambda chat, storage: {},
    ("get", "/chat/sessions/{session_id}/facts"): lambda chat, storage: {},
    ("post", "/chat/sessions/{session_id}/facts/preserve"): lambda chat, storage: {"json": {"fact_ids": ["f"]}},
}


class _History:
    """What the validator asks of ``ChatHistoryManager``: the recorded owner and where the chat files are."""

    def __init__(self, directory, owners: dict):
        self.directory, self.owners = str(directory), owners
        for chat_id in owners:
            (directory / f"{chat_id}_chat.json").write_text("{}", encoding="utf-8")

    async def get_session_owner(self, session_id):
        return self.owners.get(session_id)

    def _sanitize_session_id(self, session_id):
        return session_id

    def _get_chats_directory(self):
        return self.directory


def _manager(storage) -> ChatKnowledgeManager:
    manager = object.__new__(ChatKnowledgeManager)
    manager.knowledge_base = create_autospec(KnowledgeBase, instance=True)
    manager.knowledge_base.search.return_value = []
    manager.knowledge_base.ownership_manager = KnowledgeOwnership(None)
    manager.chat_contexts = {ALICE: ChatKnowledgeContext(chat_id=ALICE), BOB: ChatKnowledgeContext(chat_id=BOB)}
    manager.file_associations, manager.pending_decisions = {}, {}
    manager.storage_dir = str(storage)
    manager.compile_chat_to_knowledge = AsyncMock(return_value={})
    return manager


@pytest.fixture
def world(monkeypatch, tmp_path):
    """An app over the router; ``world.sign_in(name)`` picks the caller, ``world.shares`` who a chat is shared with."""
    storage, chats = tmp_path / "storage", tmp_path / "chats"
    storage.mkdir()
    chats.mkdir()
    state = SimpleNamespace(user={}, shares=set(), storage=storage, manager=_manager(storage))

    def sign_in(name: str, role: str = "user") -> None:
        state.user = {"username": name, "user_id": name, "role": role}

    async def signed_in(*_args, **_kwargs):
        return state.user

    async def shared(_validator, session_id, user_id):
        return (session_id, user_id) in state.shares

    monkeypatch.setattr("security.session_posture.resolve_human_user", signed_in)
    monkeypatch.setattr("security.session_posture.enforce_session_company", AsyncMock())
    monkeypatch.setattr("api.chat_knowledge_access.get_redis_client", AsyncMock())
    monkeypatch.setattr(SessionOwnershipValidator, "is_shared_with_user", shared)

    app = FastAPI()
    app.include_router(router, prefix=PREFIX)
    app.dependency_overrides[get_current_user] = lambda: state.user
    app.dependency_overrides[require_session_company] = lambda: None
    facts = MagicMock()
    facts.get_facts_by_session = AsyncMock(return_value=[])
    facts.get_fact = MagicMock(return_value=None)
    app.state.knowledge_base = facts
    app.state.chat_history_manager = _History(chats, {ALICE: "alice", BOB: "bob"})
    setattr(app.state, MANAGER_STATE_KEY, state.manager)
    state.app, state.sign_in = app, sign_in
    sign_in("alice")
    with TestClient(app) as client:
        state.client = client
        yield state


def _send(world, route, chat: str):
    method, path = route
    url = PREFIX + path.replace("{chat_id}", chat).replace("{session_id}", chat)
    return world.client.request(method.upper(), url, **CHAT_ROUTES[route](chat, world.storage))


def test_every_route_of_the_router_is_listed(world):
    """A new route fails here until it is listed, and then the cross-user test asks it."""
    declared = {
        (method, path.removeprefix(PREFIX))
        for path, operations in world.app.openapi()["paths"].items()
        for method in operations
    }

    assert declared == set(CHAT_ROUTES) | NO_CHAT_ROUTES


@pytest.mark.parametrize("route", sorted(CHAT_ROUTES), ids=" ".join)
def test_another_user_s_chat_answers_as_an_unknown_one(world, route):
    world.sign_in("bob")

    refused = _send(world, route, ALICE)

    assert refused.status_code == 404, refused.text
    assert ALICE in world.manager.chat_contexts and not world.manager.chat_contexts[ALICE].temporary_knowledge
    assert not world.manager.file_associations and not list(world.storage.iterdir())


@pytest.mark.parametrize("route", sorted(CHAT_ROUTES), ids=" ".join)
def test_the_owner_still_works(world, route):
    answered = _send(world, route, ALICE)

    assert answered.status_code == 200, answered.text


def test_a_person_the_chat_is_shared_with_keeps_access(world):
    world.shares.add((ALICE, "bob"))
    world.sign_in("bob")

    assert _send(world, ("get", "/knowledge/pending/{chat_id}"), ALICE).status_code == 200


def test_only_creating_a_context_takes_an_id_that_is_not_stored(world):
    assert _send(world, ("post", "/context/create"), NEW).status_code == 200
    for route in sorted(set(CHAT_ROUTES) - {("post", "/context/create")}):
        assert _send(world, route, NEW).status_code == 404, route


def _found(world, **body) -> list:
    response = world.client.post(f"{PREFIX}/search", json={"query": "zebra", **body})
    assert response.status_code == 200, response.text
    return [item["content"] for item in response.json()["data"]["results"]]


def test_a_search_naming_no_chat_reads_the_caller_s_own_temporary_items(world):
    added = world.client.post(f"{PREFIX}/knowledge/add_temporary", json={"chat_id": ALICE, "content": "zebra note"})
    assert added.status_code == 200, added.text

    assert _found(world) == ["zebra note"]
    world.sign_in("bob")
    assert _found(world) == []
    world.sign_in("root", role="admin")
    assert _found(world) == []  # an admin may open the chat by id, an unscoped search does not sweep it in
    assert _found(world, chat_id=ALICE) == ["zebra note"]


def _associate(world, path) -> int:
    body = {"chat_id": ALICE, "file_path": str(path), "association_type": "upload"}
    return world.client.post(f"{PREFIX}/files/associate", json=body).status_code


def test_only_a_file_of_the_chat_in_chat_storage_can_be_associated(world, tmp_path):
    theirs = world.storage / f"{BOB}_notes.txt"
    outside = tmp_path / f"{ALICE}_notes.txt"

    for path in (outside, theirs, world.storage / ".." / outside.name, world.storage / "sub" / f"{ALICE}_x.txt"):
        assert _associate(world, path) == 400, path
    assert not world.manager.file_associations
    assert _associate(world, world.storage / f"{ALICE}_notes.txt") == 200
