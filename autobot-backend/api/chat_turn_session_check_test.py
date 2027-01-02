# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A chat id in a turn's request body is checked before the turn uses it (#14010).

The routes and the ownership validator are real; the model, the message storage and the share table are doubles,
and the chats are files in a temporary directory.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from api import chat
from services.feature_flags import EnforcementMode
from tests._behaviour_app import behaviour_client, build_app

_SID = "6a1d0b6f-2c3d-4e4f-9a01-1b2c3d4e5f60"
_USER = {"username": "alice", "user_id": "u-1", "role": "user"}
_OWNER_KEY = f"chat_session_owner:{_SID}"
_ROUTES = ["/api/chat", "/api/chat/message", "/api/chat/stream", "/api/ai-stack", "/api/stream-ai-stack"]


class _Redis:
    """The calls the ownership validator makes, over one dict."""

    def __init__(self) -> None:
        self.values: dict = {}

    async def get(self, key):
        return self.values.get(key)

    async def set(self, key, value, nx=False, ex=None):
        if nx and key in self.values:
            return None
        self.values[key] = value
        return True

    async def eval(self, _script, _numkeys, key, expected):  # the one script used here: compare and delete
        if self.values.get(key) != expected:
            return 0
        del self.values[key]
        return 1

    async def sadd(self, *_args):
        return 1

    async def srem(self, *_args):
        return 1

    async def expire(self, *_args):
        return True


class _Chats:
    """The chat files and the manager calls the check makes on them."""

    def __init__(self, directory) -> None:
        self.directory = directory

    def chats_directory(self) -> str:
        return str(self.directory)

    _get_chats_directory = chats_directory

    def _sanitize_session_id(self, session_id: str) -> None:
        return None

    def owner(self, session_id: str = _SID) -> str | None:
        path = self.directory / f"{session_id}_chat.json"
        return json.loads(path.read_text(encoding="utf-8"))["metadata"]["owner"] if path.exists() else None

    async def save_session(self, session_id, messages=None, metadata=None, append=False) -> None:
        path = self.directory / f"{session_id}_chat.json"
        stored = json.dumps({"metadata": metadata, "messages": messages})
        await asyncio.to_thread(path.write_text, stored, encoding="utf-8")

    async def get_session_owner(self, session_id):
        return self.owner(session_id)

    async def get_session_company(self, session_id):
        return None

    async def get_session(self, session_id):
        return {}


@pytest.fixture
def access(monkeypatch, tmp_path) -> SimpleNamespace:
    """The real validator's surroundings: the signed-in user, the enforcement mode, the shares, the login switch."""
    redis, shared = _Redis(), set()
    flags = SimpleNamespace(
        get_enforcement_mode=AsyncMock(return_value=EnforcementMode.ENFORCED),
        get_endpoint_enforcement=AsyncMock(return_value=None),
    )
    middleware = MagicMock(enable_auth=True)
    monkeypatch.setattr("autobot_shared.redis_client.get_redis_client", AsyncMock(return_value=redis))
    monkeypatch.setattr("services.feature_flags.get_feature_flags", AsyncMock(return_value=flags))
    monkeypatch.setattr("services.access_control_metrics.get_metrics_service", AsyncMock(return_value=None))
    signed_in = AsyncMock(return_value=_USER)
    monkeypatch.setattr("security.session_posture.resolve_human_user", signed_in)
    monkeypatch.setattr("security.session_ownership.get_auth_middleware", lambda: middleware)
    monkeypatch.setattr(
        "security.session_ownership.SessionOwnershipValidator.is_shared_with_user",
        AsyncMock(side_effect=lambda _session_id, user_id: user_id in shared),
    )
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    monkeypatch.setattr("chat_history.legacy_transcripts.legacy_conversation_transcripts_dir", lambda: legacy)
    return SimpleNamespace(
        redis=redis, shared=shared, flags=flags, middleware=middleware, legacy=legacy, signed_in=signed_in
    )


class _Workflow:
    """Stands in for ``ChatWorkflowManager``: records that a turn reached it and yields nothing."""

    def __init__(self) -> None:
        self.asked = MagicMock()

    async def process_message_stream(self, **kwargs):
        self.asked(**kwargs)
        for item in ():
            yield item


def _model() -> MagicMock:
    """An LLM service whose ``stream`` records that it was asked."""
    llm = MagicMock()

    async def _stream(messages, **kwargs):
        llm.asked()
        yield "hi"

    llm.stream = _stream
    return llm


@pytest.fixture
def turn(monkeypatch) -> SimpleNamespace:
    """Everything a turn does with the id or the message, as doubles."""
    llm = _model()
    doubles = {
        "scan_chat_message": MagicMock(side_effect=lambda text, _sid=None: text),
        "_validate_and_pin_provider": MagicMock(),
        "_store_and_log_user_message": AsyncMock(return_value="user-1"),
        "_get_chat_context": AsyncMock(return_value=[]),
        "_build_llm_context": MagicMock(return_value=[]),
        "_resolve_chat_reasoning_effort": AsyncMock(return_value="auto"),
        "_generate_ai_response": AsyncMock(return_value=({"content": "hi", "metadata": {}}, None)),
        "retrieve_citations": AsyncMock(return_value=[]),
        "_apply_context_overflow": AsyncMock(return_value={}),
        "_store_and_log_ai_response": AsyncMock(return_value="ai-1"),
        "_store_ai_stack_user_message": AsyncMock(return_value="user-1"),
        "_get_ai_stack_chat_context": AsyncMock(return_value=[]),
        "_enhance_with_knowledge_base": AsyncMock(return_value=([], [])),
        "_generate_ai_stack_chat_response": AsyncMock(return_value={"content": "hi", "metadata": {}}),
        "_store_ai_stack_ai_response": AsyncMock(return_value="ai-1"),
        "get_llm_service": MagicMock(return_value=llm),
    }
    for name, double in doubles.items():
        monkeypatch.setattr(chat, name, double)
    return SimpleNamespace(llm=llm, **doubles)


@pytest.fixture
def chats(tmp_path) -> _Chats:
    directory = tmp_path / "chats"  # its own folder: other fixtures write under tmp_path too
    directory.mkdir()
    return _Chats(directory)


@pytest.fixture
def client(chats, access, turn) -> TestClient:
    application = build_app(
        chat.router,
        "/api",
        {
            chat.get_current_user: lambda: _USER,
            chat.provide_config_manager: lambda: MagicMock(),
            chat.provide_knowledge_base: lambda: MagicMock(),
        },
    )
    application.state.chat_history_manager = chats
    application.state.chat_workflow_manager = _Workflow()
    return behaviour_client(application)


def _post(client, url: str, **fields):
    message = {"content": "hello", "session_id": _SID, **fields}
    return client.post(url, json={"message": message} if url.endswith("ai-stack") else message)


def _seed(chats: _Chats, owner: str) -> None:
    path = chats.directory / f"{_SID}_chat.json"
    path.write_text(json.dumps({"metadata": {"owner": owner}}), encoding="utf-8")


def _assert_turn_ran(turn, url: str, response) -> None:
    assert response.status_code == 200
    assert '"type": "error"' not in response.text
    stored = turn._store_ai_stack_user_message if url.endswith("ai-stack") else turn._store_and_log_user_message
    stored.assert_awaited_once()


def _assert_nothing_used_the_id(turn) -> None:
    for double in (
        turn._store_and_log_user_message,
        turn._get_chat_context,
        turn._generate_ai_response,
        turn._store_and_log_ai_response,
        turn._store_ai_stack_user_message,
        turn._get_ai_stack_chat_context,
        turn._generate_ai_stack_chat_response,
        turn._store_ai_stack_ai_response,
    ):
        double.assert_not_awaited()
    turn.llm.asked.assert_not_called()


@pytest.mark.parametrize("url", _ROUTES)
def test_the_owner_has_a_turn(client, chats, turn, url) -> None:
    _seed(chats, "alice")

    _assert_turn_ran(turn, url, _post(client, url))


@pytest.mark.parametrize("url", _ROUTES)
def test_another_users_chat_is_refused_before_anything_uses_the_id(client, chats, turn, url) -> None:
    _seed(chats, "bob")

    response = _post(client, url, provider="ollama")

    assert response.status_code == 403
    assert response.headers["content-type"].startswith("application/json")  # refused before a stream opens
    _assert_nothing_used_the_id(turn)
    turn.scan_chat_message.assert_not_called()
    turn._validate_and_pin_provider.assert_not_called()
    assert chats.owner() == "bob"


@pytest.mark.parametrize("url", _ROUTES)
def test_a_new_id_starts_a_chat_that_its_creator_owns(client, chats, access, turn, url) -> None:
    _assert_turn_ran(turn, url, _post(client, url))

    assert chats.owner() == "alice"
    assert access.redis.values[_OWNER_KEY] == "alice"
    access.redis.values.clear()  # the cached owner lapses; the chat file still says who owns it
    assert _post(client, url).status_code == 200


@pytest.mark.parametrize("url", _ROUTES)
def test_a_person_the_chat_is_shared_with_has_a_turn_and_does_not_become_owner(
    client, chats, access, turn, url
) -> None:
    _seed(chats, "bob")
    access.shared.add("u-1")

    _assert_turn_ran(turn, url, _post(client, url))

    assert chats.owner() == "bob"


@pytest.mark.parametrize("url", _ROUTES)
def test_with_login_switched_off_no_chat_is_refused(client, chats, access, turn, url) -> None:
    _seed(chats, "bob")
    access.middleware.enable_auth = False

    _assert_turn_ran(turn, url, _post(client, url))

    assert chats.owner() == "bob"


@pytest.mark.parametrize("mode", [EnforcementMode.DISABLED, EnforcementMode.LOG_ONLY])
def test_a_mode_that_does_not_block_changes_no_owner(client, chats, access, turn, mode) -> None:
    _seed(chats, "bob")
    access.flags.get_enforcement_mode.return_value = mode

    _assert_turn_ran(turn, "/api/chat", _post(client, "/api/chat"))

    assert chats.owner() == "bob"


def test_a_new_chat_has_an_owner_even_while_enforcement_is_disabled(client, chats, access) -> None:
    access.flags.get_enforcement_mode.return_value = EnforcementMode.DISABLED

    assert _post(client, "/api/chat").status_code == 200

    assert chats.owner() == "alice"


def test_a_violation_let_through_does_not_make_the_caller_owner(client, chats, access) -> None:
    access.flags.get_enforcement_mode.return_value = EnforcementMode.LOG_ONLY
    access.redis.values[_OWNER_KEY] = "bob"  # claimed, not stored yet

    assert _post(client, "/api/chat").status_code == 200

    assert chats.owner() is None


@pytest.mark.parametrize("url", _ROUTES)
def test_a_request_with_no_id_is_answered_without_the_check(client, turn, monkeypatch, url) -> None:
    check = AsyncMock(return_value={})
    monkeypatch.setattr(chat, "validate_chat_ownership", check)
    body = {"content": "hello"}

    response = client.post(url, json={"message": body} if url.endswith("ai-stack") else body)

    assert response.status_code == 422  # the request schema requires the field
    _post(client, url, session_id="")
    check.assert_not_awaited()


@pytest.mark.parametrize("url", _ROUTES)
def test_a_badly_formed_id_keeps_the_routes_own_answer_and_stores_nothing(
    client, chats, turn, monkeypatch, url
) -> None:
    check = AsyncMock(return_value={})
    monkeypatch.setattr(chat, "validate_chat_ownership", check)

    response = _post(client, url, session_id="not a chat id")

    assert response.status_code != 403
    check.assert_not_awaited()
    _assert_nothing_used_the_id(turn)
    assert list(chats.directory.iterdir()) == []


def test_a_blank_message_starts_no_chat_on_the_ai_stack_stream(client, chats, turn) -> None:
    assert _post(client, "/api/stream-ai-stack", content="   ").status_code == 400

    _assert_nothing_used_the_id(turn)
    assert list(chats.directory.iterdir()) == []


_MESSAGE_URL = f"/api/chats/{_SID}/message"


def _send_by_id(client):
    return client.post(_MESSAGE_URL, json={"message": "hello"})


def _direct(client):
    return client.post("/api/chat/direct", json={"message": "yes", "chat_id": _SID})


@pytest.mark.parametrize("send", [_send_by_id, _direct])
def test_a_chat_started_by_a_workflow_route_keeps_its_owner(client, chats, access, send) -> None:
    assert send(client).status_code == 200
    assert chats.owner() == "alice"

    access.redis.values.clear()  # the cached owner lapses

    assert send(client).status_code == 200
    assert client.app.state.chat_workflow_manager.asked.call_count == 2


@pytest.mark.parametrize("send", [_send_by_id, _direct, lambda client: _post(client, "/api/chat")])
def test_a_stored_chat_takes_no_lease(client, chats, monkeypatch, send) -> None:
    lease = MagicMock()
    monkeypatch.setattr("api.chat_turn_access.session_lease", lease)
    _seed(chats, "alice")

    assert send(client).status_code == 200

    lease.assert_not_called()


def _assert_refused_and_left_to_its_owner(client, chats, access, turn, send) -> None:
    for _attempt in ("the refused turn", "the next one"):
        assert send(client).status_code == 403
    assert chats.owner() == "bob"
    _assert_nothing_used_the_id(turn)
    client.app.state.chat_workflow_manager.asked.assert_not_called()

    bob = {"username": "bob", "user_id": "u-2", "role": "user"}
    access.signed_in.return_value = bob
    client.app.dependency_overrides[chat.get_current_user] = lambda: bob
    assert send(client).status_code == 200


@pytest.mark.parametrize("send", [_send_by_id, _direct, lambda client: _post(client, "/api/chat")])
def test_a_chat_another_user_stores_before_the_lease_is_held_is_refused(
    client, chats, access, turn, monkeypatch, send
) -> None:
    @asynccontextmanager
    async def _lease_after_another_writer(session_id, operation):
        _seed(chats, "bob")
        yield

    monkeypatch.setattr("api.chat_turn_access.session_lease", _lease_after_another_writer)

    _assert_refused_and_left_to_its_owner(client, chats, access, turn, send)


def test_a_chat_another_user_stores_right_after_the_check_is_refused(client, chats, access, turn, monkeypatch) -> None:
    check = chat.validate_chat_ownership

    async def _check_then_another_writer(chat_id, request):
        verdict = await check(chat_id, request)
        _seed(chats, "bob")
        return verdict

    monkeypatch.setattr(chat, "validate_chat_ownership", _check_then_another_writer)

    _assert_refused_and_left_to_its_owner(client, chats, access, turn, lambda c: _post(c, "/api/chat"))


@pytest.mark.parametrize("send", [_send_by_id, lambda client: _post(client, "/api/chat")])
def test_an_id_held_by_a_legacy_transcript_gets_no_new_owner(client, chats, access, send) -> None:
    (access.legacy / f"{_SID}.json").write_text("{}", encoding="utf-8")

    assert send(client).status_code == 200

    assert chats.owner() is None
