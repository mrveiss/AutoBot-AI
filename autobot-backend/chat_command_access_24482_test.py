# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Goals and tasks given as commands, how commands are read, and who a chat route or command answers (#24482)."""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException, WebSocketDisconnect

import slash_command_handler
from api import a2a, agent
from api import chat as chat_api
from api import chat_admission, intelligent_agent, orchestration
from api.chat_turn_access import record_new_chat_owner
from api.schemas_agent import GoalRequest, TaskSendRequest
from api.schemas_agent_requests import GoalPayload, MultiAgentTaskPayload
from api.schemas_chat import ChatMessage
from api.schemas_workflows import WorkflowRequest
from chat_command_gate import COMMANDS_UNAVAILABLE, is_known_command, masked_saved_messages
from chat_workflow.slash_turn import HTTP_REQUEST_SCOPE_KEY, command_caller
from security.session_posture_equivalence_14016_test import _drive
from services.workflow_automation import routes as workflow_routes
from slash_command_handler import ASSESSMENT_FAILED, ASSESSMENT_REFUSED, get_slash_command_handler
from slash_secrets_command import secrets_command_args

_VALUE = "x" * 16
_TYPED = f"/secrets add db password {_VALUE}"
_ADMIN = {"username": "root", "user_id": "u-root", "role": "admin"}
_CASES = json.loads((Path(__file__).parent / "chat_command_cases_24482.json").read_text(encoding="utf-8"))


class _Reached(Exception):
    """A stand-in for a model, an agent or a store was reached."""


def _unreachable() -> AsyncMock:
    return AsyncMock(side_effect=_Reached)


def _app(**state) -> SimpleNamespace:
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(**state)))


def _layer(allows: bool = True) -> MagicMock:
    return MagicMock(check_permission=MagicMock(return_value=allows))


def _refused(raised) -> bool:
    return (raised.value.status_code, raised.value.detail) == (400, COMMANDS_UNAVAILABLE)


# --- one table, read by the browser's test too


@pytest.mark.parametrize("case", _CASES, ids=[repr(case["text"])[:30] for case in _CASES])
def test_a_command_is_read_the_same_way_as_in_the_browser(case):
    read = (secrets_command_args(case["text"]) is not None, is_known_command(case["text"]))

    assert read == (case["secrets"], case["known"])


async def test_a_saved_line_without_a_name_matches_the_named_one_the_history_holds():
    named = "/secrets add db password **********"
    history = SimpleNamespace(load_session=AsyncMock(return_value=[{"sender": "user", "text": named}]))

    saved = await masked_saved_messages(history, "chat-1", [{"sender": "user", "content": _TYPED}])

    assert saved[0]["content"] == named


# --- goals and tasks


async def test_a_goal_that_is_a_command_reaches_no_log_event_or_agent():
    layer = _layer()
    request = _app(orchestrator=MagicMock(), security_layer=layer)

    with pytest.raises(HTTPException) as raised:
        await agent.receive_goal(request, GoalPayload(goal=_TYPED), current_user=_ADMIN)

    assert _refused(raised)
    assert layer.method_calls == []


async def test_the_orchestrated_and_coordinated_goals_refuse_it(monkeypatch):
    client = _unreachable()
    monkeypatch.setattr(agent, "get_ai_stack_client", client)

    with pytest.raises(HTTPException) as orchestrated:
        await agent.execute_orchestrated_goal(
            GoalPayload(goal=_TYPED), MagicMock(), config=None, knowledge_base=None, current_user=_ADMIN
        )
    with pytest.raises(HTTPException) as coordinated:
        await agent.coordinate_multi_agent_task(
            MultiAgentTaskPayload(task=_TYPED, agents=["a"]), MagicMock(), current_user=_ADMIN
        )

    assert _refused(orchestrated) and _refused(coordinated)
    client.assert_not_awaited()


async def test_an_a2a_task_that_is_a_command_is_not_created(monkeypatch):
    manager = MagicMock()
    monkeypatch.setattr(a2a._a2a_limiter, "check_or_429", AsyncMock())
    monkeypatch.setattr(a2a, "get_trust_manager", MagicMock)
    monkeypatch.setattr(a2a, "get_task_manager", manager)

    with pytest.raises(HTTPException) as raised:
        await a2a.submit_task(
            TaskSendRequest(message=_TYPED),
            MagicMock(),
            MagicMock(),
            x_a2a_agent_id="peer",
            authorization=None,
            current_user=_ADMIN,
        )

    assert _refused(raised)
    manager.assert_not_called()


async def test_a_workflow_is_not_planned_from_a_command(monkeypatch):
    planner = MagicMock()
    monkeypatch.setattr(workflow_routes, "require_command_permission", lambda _user: None)
    monkeypatch.setattr(workflow_routes, "get_workflow_manager", planner)
    body = {"user_request": _TYPED, "session_id": "chat-1"}

    with pytest.raises(HTTPException) as raised:
        await workflow_routes.create_workflow_from_chat(body, current_user=_ADMIN)

    assert _refused(raised)
    planner.assert_not_called()


@pytest.mark.parametrize("goal, allows, status", [(_TYPED, True, 400), ("list files", False, 403)])
async def test_the_intelligent_agent_is_not_asked(monkeypatch, goal, allows, status):
    asked = _unreachable()
    monkeypatch.setattr(intelligent_agent, "get_agent", asked)
    call = intelligent_agent.process_natural_language_goal(
        GoalRequest(goal=goal), _app(security_layer=_layer(allows)), current_user=_ADMIN
    )

    try:
        answered = (await call).status_code
    except HTTPException as exc:
        answered = exc.status_code

    assert answered == status
    asked.assert_not_awaited()


@pytest.mark.parametrize("goal, allows", [(_TYPED, True), ("list files", False)], ids=["command", "no-permission"])
async def test_the_intelligent_agent_socket_asks_it_nothing(monkeypatch, goal, allows):
    ran = MagicMock(side_effect=_Reached)
    monkeypatch.setattr(intelligent_agent, "enforce_ws_origin", AsyncMock(return_value=True))
    monkeypatch.setattr(intelligent_agent, "authenticate_websocket", AsyncMock(return_value=_ADMIN))
    monkeypatch.setattr(intelligent_agent, "accept_websocket", AsyncMock())
    monkeypatch.setattr(
        intelligent_agent,
        "get_agent",
        AsyncMock(return_value=SimpleNamespace(process_natural_language_goal=ran)),
    )
    socket = _app(security_layer=_layer(allows))
    socket.receive_json = AsyncMock(side_effect=[{"goal": goal}, WebSocketDisconnect()])
    socket.send_json = AsyncMock()

    await intelligent_agent.websocket_stream(socket)

    assert socket.send_json.await_args_list[0].args[0]["type"] == "error"
    ran.assert_not_called()


# --- chat routes that take the chat's id from the body


def _caller(monkeypatch, owner):
    """The real ownership check, enforced, for the user ``alice`` and a chat owned by *owner* (None: a new one)."""
    case = {"redis": owner, "shared": False, "ctx_org": None, "user": "alice", "role": "user", "org": None}
    return _drive(monkeypatch, {**case, "auth": True, "file": owner, "mode": "enforced"})


def _chat_message(session_id: str = "session-0001") -> ChatMessage:
    return ChatMessage(content="hello", role="user", session_id=session_id)


async def _admit(request=None) -> str:
    """One message from a body route, as far as the turn: checked, passed on, its owner written."""
    return await chat_admission.admitted_content(
        _chat_message(), request or MagicMock(method="POST"), lambda content, _chat: content
    )


@pytest.mark.parametrize("owner", ["alice", None], ids=["own", "new"])
async def test_ones_own_and_a_new_chat_are_taken(monkeypatch, tmp_path, owner):
    _caller(monkeypatch, owner)
    monkeypatch.setattr(chat_api, "get_chat_history_manager", lambda _request: _Chats(tmp_path))

    assert await _admit() == "hello"


def _routes(request):
    message = _chat_message()
    return {
        "chat": lambda: chat_api.send_message(_ADMIN, message, request, config_manager={}, knowledge_base=None),
        "chat-stream": lambda: chat_api.stream_message(_ADMIN, message, request),
        "ai-stack": lambda: chat_api.chat_ai_stack(_ADMIN, message, request, None, config={}, knowledge_base=None),
        "stream-ai-stack": lambda: chat_api.stream_ai_stack_chat(_ADMIN, message, request, None),
    }


@pytest.mark.parametrize("route", ["chat", "chat-stream", "ai-stack", "stream-ai-stack"])
async def test_another_persons_chat_is_not_read_or_written(monkeypatch, route):
    _caller(monkeypatch, "bob")
    history = MagicMock()
    monkeypatch.setattr(chat_api, "get_chat_history_manager", lambda _request: history)
    monkeypatch.setattr(chat_api, "get_llm_service", MagicMock)

    with pytest.raises(HTTPException) as raised:
        await _routes(MagicMock(method="POST"))[route]()

    assert raised.value.status_code == 403
    assert history.method_calls == []


async def test_a_command_is_not_answered_for_by_the_content_scan(monkeypatch):
    monkeypatch.setattr(chat_api, "validate_chat_ownership", AsyncMock(return_value={}))
    scan = MagicMock(side_effect=_Reached)
    message = ChatMessage(content=_TYPED, role="user", session_id="chat-1")

    assert await chat_admission.admitted_content(message, MagicMock(), scan) == _TYPED
    with pytest.raises(_Reached):
        await chat_admission.admitted_content(_chat_message(), MagicMock(), scan)


# --- the assessment commands


def _admits(monkeypatch, admitted: bool) -> None:
    outcome = {"return_value": True} if admitted else {"side_effect": HTTPException(status_code=403)}
    monkeypatch.setattr("auth_middleware.check_admin_permission", AsyncMock(**outcome))


async def _run(command: str, request) -> str:
    with command_caller({HTTP_REQUEST_SCOPE_KEY: request} if request else None):
        return (await get_slash_command_handler().execute(command, chat_id="chat-1")).content


@pytest.mark.parametrize("command", ["/scan 10", "/security list"])
@pytest.mark.parametrize("request_, admitted", [(None, True), (MagicMock(), False)], ids=["no-caller", "not-admitted"])
async def test_the_assessment_commands_follow_their_pages_rules(monkeypatch, command, request_, admitted):
    _admits(monkeypatch, admitted)
    manager = MagicMock()
    monkeypatch.setattr("services.security_workflow_manager.get_security_workflow_manager", manager)

    assert await _run(command, request_) == ASSESSMENT_REFUSED
    manager.assert_not_called()
    assert slash_command_handler.assessment_caller.get() is None


@pytest.mark.parametrize("command", ["/scan 10", "/security list"])
async def test_an_admitted_callers_failure_is_a_fixed_sentence(monkeypatch, command):
    _admits(monkeypatch, True)
    monkeypatch.setattr(
        "services.security_workflow_manager.get_security_workflow_manager",
        MagicMock(side_effect=RuntimeError("inner detail")),
    )

    assert await _run(command, MagicMock()) == ASSESSMENT_FAILED


# --- a chat created through a body route keeps its owner


class _Chats:
    """Chat files as far as ownership reads them: where they are, and the owner each records."""

    def __init__(self, directory: Path):
        self.directory = directory

    def chats_directory(self) -> str:
        return str(self.directory)

    _get_chats_directory = chats_directory

    def _sanitize_session_id(self, session_id: str) -> None:
        return None

    def file(self, session_id: str) -> Path:
        return self.directory / f"{session_id}_chat.json"

    def write(self, session_id: str, content: dict) -> None:
        self.file(session_id).write_text(json.dumps(content), encoding="utf-8")

    def read(self, session_id: str) -> dict:
        path = self.file(session_id)
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    async def save_session(self, session_id: str, metadata: dict, append: bool, messages: list | None = None) -> None:
        self.write(session_id, {"metadata": metadata})

    async def get_session_owner(self, session_id: str) -> str | None:
        return self.read(session_id).get("metadata", {}).get("owner")


def _enforced_for(monkeypatch, user: str, chats: _Chats):
    """The enforced check for *user*, over *chats*, with no owner in the cache."""
    case = {"redis": None, "shared": False, "ctx_org": None, "user": user, "role": "user", "org": None}
    redis = _drive(monkeypatch, {**case, "auth": True, "file": None, "mode": "enforced"})
    monkeypatch.setattr("utils.chat_utils.get_chat_history_manager", lambda _request: chats)
    monkeypatch.setattr(chat_api, "get_chat_history_manager", lambda _request: chats)
    monkeypatch.setattr(
        "chat_history.session_file.session_file_exists",
        AsyncMock(side_effect=lambda _manager, session_id: chats.file(session_id).exists()),
    )
    return redis


async def test_the_owner_of_a_new_chat_outlives_the_cache_entry(monkeypatch, tmp_path):
    chats = _Chats(tmp_path)
    reply = MagicMock(model_dump=MagicMock(return_value={}))
    monkeypatch.setattr(chat_api, "process_chat_message", AsyncMock(return_value=reply))
    monkeypatch.setattr(chat_api, "get_chat_history_manager", lambda _request: chats)
    monkeypatch.setattr(chat_api, "get_llm_service", MagicMock)
    monkeypatch.setattr(chat_api, "get_memory_interface", lambda _request: None)
    monkeypatch.setattr(chat_api, "scan_chat_message", lambda content, _chat: content)
    alice = {"username": "alice", "user_id": "alice", "role": "user"}

    _enforced_for(monkeypatch, "alice", chats)
    await chat_api.send_message(alice, _chat_message(), MagicMock(method="POST"), {}, None)
    # the cache never answers with an owner here, as after its entry has expired
    await _admit()
    _enforced_for(monkeypatch, "bob", chats)
    with pytest.raises(HTTPException) as raised:
        await _admit()

    assert await chats.get_session_owner("session-0001") == "alice"
    assert raised.value.status_code == 403


_CLAIMED = {"reason": "legacy_migration", "user_data": {"username": "alice"}}
_CACHED = {"reason": "owner_match", "user_data": {"username": "alice"}}


async def test_an_ownerless_chat_that_has_a_file_is_not_stamped(monkeypatch, tmp_path):
    chats = _Chats(tmp_path)
    chats.write("session-0001", {})
    monkeypatch.setattr(chat_api, "get_chat_history_manager", lambda _request: chats)

    await record_new_chat_owner("session-0001", MagicMock(), _CACHED)

    assert await chats.get_session_owner("session-0001") is None


async def test_a_stored_chat_with_an_older_kind_of_name_is_still_taken(monkeypatch, tmp_path):
    chats = _Chats(tmp_path)
    chats.write("trip.notes", {})
    monkeypatch.setattr(chat_api, "get_chat_history_manager", lambda _request: chats)

    await record_new_chat_owner("trip.notes", MagicMock(), _CACHED)

    assert chats.read("trip.notes") == {}


@pytest.mark.parametrize("session_id", ["new.chat", "../elsewhere"])
async def test_a_new_chat_with_an_unusable_name_is_a_client_error(monkeypatch, tmp_path, session_id):
    monkeypatch.setattr(chat_api, "get_chat_history_manager", lambda _request: _Chats(tmp_path))

    with pytest.raises(HTTPException) as raised:
        await record_new_chat_owner(session_id, MagicMock(), _CLAIMED)

    assert raised.value.status_code == 422


async def test_a_claim_made_by_another_route_still_gets_its_owner_written(monkeypatch, tmp_path):
    chats = _Chats(tmp_path)
    redis = _enforced_for(monkeypatch, "alice", chats)
    claim = await chat_api.validate_chat_ownership("session-0001", MagicMock(method="POST"))
    redis.owner = "alice"  # what that claim left in the cache

    await _admit()

    assert claim["reason"] == "legacy_migration"
    assert await chats.get_session_owner("session-0001") == "alice"


@pytest.mark.parametrize("content", ["/help", "refused by the scan", "hello"], ids=["command", "scan", "provider"])
async def test_a_refused_message_leaves_no_chat(monkeypatch, tmp_path, content):
    chats = _Chats(tmp_path)
    _enforced_for(monkeypatch, "alice", chats)
    message = ChatMessage(content=content, role="user", session_id="session-0001")
    refusal = MagicMock(side_effect=HTTPException(status_code=422))
    scan = refusal if content == "refused by the scan" else (lambda text, _chat: text)

    with contextlib.suppress(HTTPException):
        await chat_admission.admitted_content(message, MagicMock(method="POST"), scan, refusal)

    assert not chats.file("session-0001").exists()


@pytest.mark.parametrize("session_id", ["", "a" * 250], ids=["empty", "too-long-for-a-file-name"])
async def test_a_body_route_with_an_unusable_chat_id_is_a_client_error(session_id):
    with pytest.raises(HTTPException) as raised:
        await chat_admission.admitted_content(_chat_message(session_id=session_id), MagicMock(), MagicMock())

    assert raised.value.status_code == 422


# --- the orchestration routes


@pytest.mark.parametrize("route", ["execute_workflow", "create_workflow_plan"])
@pytest.mark.parametrize("goal, allows, status", [(_TYPED, True, 400), ("list files", False, 403)])
async def test_an_orchestration_goal_follows_the_goal_rules(monkeypatch, route, goal, allows, status):
    ran = _unreachable()
    monkeypatch.setattr(orchestration, "_ORCHESTRATOR_AVAILABLE", True)
    monkeypatch.setattr(orchestration, "create_and_execute_workflow", ran)
    monkeypatch.setattr(orchestration, "orchestrator", SimpleNamespace(create_workflow_plan=ran))
    call = getattr(orchestration, route)(WorkflowRequest(goal=goal), _app(security_layer=_layer(allows)), _ADMIN)

    try:
        answered = (await call).status_code
    except HTTPException as exc:
        answered = exc.status_code

    assert answered == status
    ran.assert_not_awaited()
