# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every chat-knowledge route acts only on the caller's own chat (#17722, #19581).

The router, the ownership validator and the knowledge manager's own methods are real; who is signed in, the stored
chats, the share table and the knowledge base are scripted.
"""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, create_autospec

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from api.chat_knowledge import router
from api.chat_knowledge_access import require_chat_ids_access
from api.chat_knowledge_manager import MANAGER_STATE_KEY, ChatKnowledgeContext, ChatKnowledgeManager
from api.user_management.dependencies import get_current_user
from autobot_shared.api_routing.router_routes import route_method_paths
from chat_history.session_listing import SessionListingMixin
from knowledge.ownership import KnowledgeOwnership
from knowledge_base import KnowledgeBase
from security.session_company import require_session_company
from security.session_ownership import SessionOwnershipValidator
from services.feature_flags import EnforcementMode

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


class _History(SessionListingMixin):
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
    manager.knowledge_base.store_fact.return_value = {"status": "success", "fact_id": "kb-1", "action": "created"}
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
    state = SimpleNamespace(user={}, shares=set(), storage=storage, chats=chats, manager=_manager(storage))
    state.owners = {ALICE: "alice", BOB: "bob"}

    def sign_in(name: str, role: str = "user") -> None:
        state.user = {"username": name, "user_id": name, "role": role}

    async def signed_in(*_args, **_kwargs):
        return state.user

    async def shared(_validator, session_id, user_id):
        return (session_id, user_id) in state.shares

    async def shared_ids(_validator, user_id):
        return [chat for chat, user in state.shares if user == user_id]

    @asynccontextmanager
    async def database():
        yield None

    async def account(username):
        return SimpleNamespace(id=f"id-{username}")

    redis = SimpleNamespace(exists=AsyncMock(return_value=False), set=AsyncMock())
    monkeypatch.setattr("security.session_posture.resolve_human_user", signed_in)
    monkeypatch.setattr("api.chat_knowledge_access.db_session_context", database)
    monkeypatch.setattr(
        "api.chat_knowledge_access.UserService", lambda _session: SimpleNamespace(get_user_by_username=account)
    )
    monkeypatch.setattr(SessionOwnershipValidator, "get_shared_sessions", shared_ids)
    monkeypatch.setattr(SessionOwnershipValidator, "set_session_owner", AsyncMock(return_value=True))
    monkeypatch.setattr("security.session_posture.enforce_session_company", AsyncMock())
    monkeypatch.setattr("api.chat_knowledge_access.get_redis_client", AsyncMock(return_value=redis))
    monkeypatch.setattr(SessionOwnershipValidator, "is_shared_with_user", shared)

    app = FastAPI()
    app.include_router(router, prefix=PREFIX)
    app.dependency_overrides[get_current_user] = lambda: state.user
    app.dependency_overrides[require_session_company] = lambda: None
    facts = MagicMock()
    facts.get_facts_by_session = AsyncMock(return_value=[])
    facts.get_fact = MagicMock(return_value=None)
    facts._get_facts_by_ids = AsyncMock(return_value=[])
    facts.ownership_manager = KnowledgeOwnership(None)
    app.state.knowledge_base = facts
    app.state.chat_history_manager = _History(chats, state.owners)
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


def test_every_route_of_the_router_is_listed():
    """A new route, hidden ones included, fails here until it is listed; then the cross-user test asks it."""
    declared = {(method.lower(), path) for method, path in route_method_paths(router)}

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


def _chat(world, chat_id: str, owner: str | None) -> None:
    """Store one more chat, recorded as *owner*'s."""
    world.owners[chat_id] = owner
    (world.chats / f"{chat_id}_chat.json").write_text("{}", encoding="utf-8")


def _create(world, chat_id: str):
    return world.client.post(f"{PREFIX}/context/create", json={"chat_id": chat_id, "topic": "t"})


def test_a_sharee_never_becomes_the_owner_of_the_context(world):
    world.shares.add((ALICE, "bob"))
    world.sign_in("bob")

    assert _create(world, ALICE).status_code == 200
    assert world.manager.chat_contexts[ALICE].user_id == "id-alice"

    del world.manager.chat_contexts[ALICE]  # the first temporary item of a chat without a context
    added = world.client.post(f"{PREFIX}/knowledge/add_temporary", json={"chat_id": ALICE, "content": "a note"})
    knowledge_id = world.manager.chat_contexts[ALICE].temporary_knowledge[0]["id"]
    decided = {"chat_id": ALICE, "knowledge_id": knowledge_id, "decision": "add_to_kb"}
    assert added.status_code == 200 and world.client.post(f"{PREFIX}/knowledge/decide", json=decided).status_code == 200
    assert world.manager.chat_contexts[ALICE].user_id == "id-alice"
    stored = world.manager.knowledge_base.store_fact.await_args.kwargs["metadata"]
    assert (stored["owner_id"], stored["visibility"]) == ("id-alice", "private")
    assert world.manager.chat_contexts[ALICE].persistent_knowledge_ids == ["kb-1"]


def test_only_a_new_chat_takes_the_caller_as_context_owner(world):
    assert _create(world, NEW).status_code == 200
    assert world.manager.chat_contexts[NEW].user_id == "alice"


def test_an_ownerless_chat_is_filed_for_the_admin_and_never_for_a_sharee(world):
    _chat(world, "nobodys-chat", None)
    world.shares.add(("nobodys-chat", "bob"))
    world.sign_in("bob")
    assert _create(world, "nobodys-chat").status_code == 200
    assert world.manager.chat_contexts["nobodys-chat"].user_id is None

    world.sign_in("root", role="admin")
    assert _create(world, "nobodys-chat").status_code == 200
    assert world.manager.chat_contexts["nobodys-chat"].user_id == "root"


def test_a_file_of_a_chat_with_a_longer_id_is_not_reachable_through_the_shorter(world):
    _chat(world, f"{ALICE}_2", "bob")

    assert _associate(world, world.storage / f"{ALICE}_2_notes.txt") == 400
    assert _associate(world, world.storage / f"{ALICE}_notes.txt") == 200


@pytest.mark.parametrize("blank", ["", "   "])
def test_a_blank_chat_id_is_refused_where_a_chat_is_required(world, blank):
    assert _create(world, blank).status_code == 400
    added = world.client.post(f"{PREFIX}/knowledge/add_temporary", json={"chat_id": blank, "content": "a note"})
    assert added.status_code == 400
    assert blank not in world.manager.chat_contexts


def test_a_search_may_name_a_blank_chat(world):
    assert _found(world, chat_id="") == []


@pytest.mark.parametrize(
    "content_type, body",
    [("application/json", b'{"chat_id": "x"}'), ("text/plain", b"\xff\xfe"), ("application/json", b"{")],
)
def test_an_upload_that_is_not_a_form_is_refused_as_a_client_error(world, content_type, body):
    url = f"{PREFIX}/files/upload/{ALICE}"

    refused = world.client.post(url, content=body, headers={"content-type": content_type})

    assert 400 <= refused.status_code < 500, refused.text


def test_an_upload_with_a_mixed_case_form_content_type_is_read_as_a_form(world):
    body = (
        b'--zz\r\nContent-Disposition: form-data; name="file"; filename="n.txt"\r\nContent-Type: text/plain\r\n\r\n'
        b'text\r\n--zz\r\nContent-Disposition: form-data; name="association_type"\r\n\r\nupload\r\n--zz--\r\n'
    )
    headers = {"content-type": "Multipart/Form-Data; boundary=zz"}

    sent = world.client.post(f"{PREFIX}/files/upload/{ALICE}", content=body, headers=headers)

    assert sent.status_code == 200, sent.text


@pytest.mark.asyncio
async def test_the_new_chat_exemption_goes_by_route_and_method_not_by_url(monkeypatch):
    asked = AsyncMock(return_value={})
    monkeypatch.setattr("api.chat_knowledge_access.require_chat_access", asked)

    for name, method, must_exist in (
        ("create_chat_context", "POST", False),
        ("create_chat_context", "GET", True),
        ("another_route", "POST", True),
    ):
        request = SimpleNamespace(
            method=method,
            scope={"route": SimpleNamespace(name=name)},
            url=SimpleNamespace(path="/x/context/create"),
            headers={},
            path_params={"chat_id": "c"},
            query_params={},
            json=AsyncMock(return_value=None),
            state=SimpleNamespace(),
        )
        await require_chat_ids_access(request)

        assert asked.await_args.kwargs["must_exist"] is must_exist, (name, method)
        assert request.state.chat_access == {"chat_id": "c"}  # the decision names its chat (#24251)


def test_an_unscoped_search_checks_only_the_caller_s_own_and_shared_chats(world, monkeypatch):
    from api import chat_knowledge_access as access

    checked, real = [], access.validate_strict_hidden

    async def recording(chat_id, request, **kwargs):
        checked.append(chat_id)
        return await real(chat_id, request, **kwargs)

    monkeypatch.setattr(access, "validate_strict_hidden", recording)
    world.sign_in("bob")
    _found(world)
    assert checked == [BOB]

    checked.clear()
    world.shares.add((ALICE, "bob"))
    _found(world)
    assert sorted(checked) == [ALICE, BOB]


@pytest.mark.parametrize("caller, filed_for", [("alice", "alice"), ("bob", "id-alice")])
def test_the_first_compile_of_a_chat_without_a_context_is_the_owner_s(world, monkeypatch, caller, filed_for):
    _chat(world, "fresh-chat", "alice")
    world.shares.add(("fresh-chat", "bob"))
    world.sign_in(caller)
    del world.manager.compile_chat_to_knowledge  # the real compile
    messages = [{"role": "user", "content": "hello"}]
    world.manager.chat_history_manager = SimpleNamespace(get_chat_history=lambda _id: {"messages": messages})
    world.manager.llm_interface = MagicMock()
    monkeypatch.setattr("api.chat_knowledge_manager.summarise_transcript", AsyncMock(return_value="summary"))

    compiled = world.client.post(f"{PREFIX}/compile", json={"chat_id": "fresh-chat"})

    assert compiled.status_code == 200, compiled.text
    assert compiled.json()["data"]["compiled"]["title"] == "Chat Session fresh-chat"
    assert compiled.json()["data"]["compiled"]["kb_id"] == "kb-1"
    stored = world.manager.knowledge_base.store_fact.await_args.kwargs["metadata"]
    assert (stored["owner_id"], stored["visibility"]) == (filed_for, "private")


@pytest.mark.parametrize(
    "answer, stored",
    [
        ({"status": "success", "fact_id": "f1"}, True),
        ({"status": "duplicate", "fact_id": "f0"}, True),
        ({"status": "error", "message": "Knowledge operation failed"}, False),
        ({"status": "success"}, False),
    ],
)
def test_a_note_counts_as_kept_only_when_the_knowledge_base_holds_it(world, answer, stored):
    world.manager.knowledge_base.store_fact.return_value = answer
    world.client.post(f"{PREFIX}/knowledge/add_temporary", json={"chat_id": ALICE, "content": "a note"})
    context = world.manager.chat_contexts[ALICE]
    decided = {"chat_id": ALICE, "knowledge_id": context.temporary_knowledge[0]["id"], "decision": "add_to_kb"}

    reply = world.client.post(f"{PREFIX}/knowledge/decide", json=decided)

    assert reply.status_code == (200 if stored else 500), reply.text
    assert context.persistent_knowledge_ids == ([answer["fact_id"]] if stored else [])


@pytest.mark.parametrize("status", [403, 503])
def test_creating_a_context_keeps_the_status_of_a_refusal(world, monkeypatch, status):
    refused = AsyncMock(side_effect=HTTPException(status_code=status, detail="refused"))
    monkeypatch.setattr("api.chat_knowledge.context_owner_id", refused)

    assert _create(world, ALICE).status_code == status


def _ownerless_entry(world) -> AsyncMock:
    """One entry of ALICE's chat with no recorded owner that everyone may read; returns the write it would get."""
    metadata = {"source_session_id": ALICE, "source_type": "chat", "visibility": "system"}
    fact = {"fact_id": "f", "content": "a note", "metadata": metadata}
    knowledge_base = world.app.state.knowledge_base
    knowledge_base._get_facts_by_ids = AsyncMock(return_value=[fact])
    knowledge_base.get_fact = MagicMock(return_value=fact)
    knowledge_base.get_session_for_fact = AsyncMock(return_value=ALICE)
    knowledge_base.update_fact = AsyncMock(return_value={"status": "success"})
    return knowledge_base.update_fact


def _enforcement(monkeypatch, mode: EnforcementMode) -> None:
    """The delete route's gate is the real one; only its stores answer from here."""
    flags = SimpleNamespace(
        get_enforcement_mode=AsyncMock(return_value=mode), get_endpoint_enforcement=AsyncMock(return_value=None)
    )
    redis = SimpleNamespace(get=AsyncMock(return_value=b"alice"))
    auth = SimpleNamespace(enable_auth=True, security_layer=MagicMock())
    monkeypatch.setattr("services.feature_flags.get_feature_flags", AsyncMock(return_value=flags))
    monkeypatch.setattr("services.access_control_metrics.get_metrics_service", AsyncMock(return_value=None))
    monkeypatch.setattr("autobot_shared.redis_client.get_redis_client", AsyncMock(return_value=redis))
    monkeypatch.setattr("security.session_ownership.get_auth_middleware", lambda: auth)


@pytest.mark.parametrize(
    "caller, mode, marked",
    [
        ("alice", EnforcementMode.DISABLED, 1),
        ("alice", EnforcementMode.LOG_ONLY, 1),
        ("alice", EnforcementMode.ENFORCED, 1),
        ("bob", EnforcementMode.DISABLED, 1),
        ("bob", EnforcementMode.LOG_ONLY, 0),
        ("bob", EnforcementMode.ENFORCED, 0),
    ],
)
def test_who_may_delete_the_chat_may_mark_its_ownerless_entries(world, monkeypatch, caller, mode, marked):
    """#24251: a shared person may delete the chat only while ownership enforcement is off, and marks only then."""
    world.shares.add((ALICE, "bob"))
    _enforcement(monkeypatch, mode)
    write = _ownerless_entry(world)
    world.sign_in(caller)

    answer = _send(world, ("post", "/chat/sessions/{session_id}/facts/preserve"), ALICE)

    assert answer.status_code == 200, answer.text
    assert (answer.json()["updated_count"], write.await_count) == (marked, marked)
