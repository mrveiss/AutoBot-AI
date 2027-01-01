# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The chat's ``/secrets`` commands follow the Secrets routes' rules (#24470).

The real routes run over a real file store in a temporary directory, and the real admin gate judges the request.
Replaced: who the request names, the audit writers, the rate limit and the stores that need a database.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from cryptography.fernet import Fernet
from starlette.requests import Request

from api import secrets as secrets_api
from api import secrets_audit
from api.chat_streaming import attach_scope
from chat_workflow.manager import ChatWorkflowManager
from chat_workflow.slash_turn import HTTP_REQUEST_SCOPE_KEY
from services.audit.outcome import attempt_unrecorded
from slash_command_handler import SlashCommandHandler
from slash_secrets_command import NO_CALLER, NOT_ADMIN, SecretsCommand, masked_chat_text

_ADMIN = {"username": "root", "user_id": "u-root", "role": "admin"}
_USER = {"username": "alice", "user_id": "u-alice", "role": "user"}
_VALUE = "x" * 16
_COMMANDS = [
    None,
    "list",
    "types",
    f"add second password {_VALUE}",
    "show kept",
    "delete kept",
    "transfer kept to-general",
]


def _request() -> Request:
    scope = {"type": "http", "method": "POST", "path": "/api/chats/chat-1/message", "headers": []}
    scope.update(query_string=b"", client=("127.0.0.1", 1), app=SimpleNamespace(state=SimpleNamespace()))
    return Request(scope)


@pytest.fixture
def world(monkeypatch, tmp_path):
    manager = secrets_api.SecretsManager()
    manager.secrets_file, manager._initialized = str(tmp_path / "secrets.json"), True
    manager.cipher = Fernet(Fernet.generate_key())
    kept = secrets_api.SecretCreateRequest(
        name="kept", type="password", scope=secrets_api.ChatSecretScope.GENERAL, value=_VALUE
    )
    manager.create_secret(kept)
    signed_in = SimpleNamespace(user=_ADMIN)
    middleware = SimpleNamespace(get_user_from_request=lambda _request: signed_in.user)
    audit, record, denied = AsyncMock(), MagicMock(), MagicMock()
    monkeypatch.setattr("auth_middleware.get_auth_middleware", lambda: middleware)
    monkeypatch.setattr("auth_rbac.audit_role_denied", denied)
    for name, stand_in in {
        "secrets_manager": manager,
        "get_auth_middleware": lambda: middleware,
        "audit_secret_op": audit,
        "audit_record": record,
        "check_rate_limit": AsyncMock(),
        "load_imported_json_secret": AsyncMock(return_value=None),
        "list_system_vault_secrets": AsyncMock(return_value=None),
        "delete_system_vault_secret": AsyncMock(return_value=False),
        "_mirror_llm_provider_key": AsyncMock(),
    }.items():
        monkeypatch.setattr(secrets_api, name, stand_in)
    return SimpleNamespace(manager=manager, signed_in=signed_in, audit=audit, record=record, denied=denied)


def _names(world) -> set:
    return {entry["name"] for entry in world.manager.list_secrets(chat_id="chat-1")}


def _operations(world) -> list:
    return [call.args[0] for call in world.audit.await_args_list]


async def _run(args, request):
    return await SecretsCommand(args, "chat-1", request).execute()


@pytest.mark.parametrize("args", _COMMANDS)
async def test_an_administrator_runs_every_command_and_no_reply_carries_a_value(world, args):
    result = await _run(args, _request())

    assert result.success is True
    assert _VALUE not in result.content


async def test_each_command_leaves_the_records_of_its_route(world):
    await _run(f"add second password {_VALUE}", _request())
    assert _operations(world) == ["CREATE"]
    assert world.manager.list_secrets(chat_id="chat-1")[-1]["owner_id"] == "u-root"

    world.audit.reset_mock()
    await _run("show second", _request())
    assert _operations(world) == ["LIST", "ACCESS"]

    world.audit.reset_mock()
    await _run("transfer second to-general", _request())
    assert _operations(world) == ["LIST", "TRANSFER"]

    world.audit.reset_mock()
    await _run("delete second", _request())
    assert _operations(world) == ["LIST", "DELETE", "DELETE"]
    assert world.audit.await_args_list[1].args[3] == "attempted"
    assert _names(world) == {"kept"}


@pytest.mark.parametrize("args", _COMMANDS)
@pytest.mark.parametrize("user, sentence", [(_USER, NOT_ADMIN), (None, NO_CALLER)], ids=["user", "nobody"])
async def test_whom_the_routes_refuse_the_commands_refuse(world, args, user, sentence):
    world.signed_in.user = user

    result = await _run(args, _request())

    assert (result.success, result.content) == (False, sentence)
    assert _names(world) == {"kept"}
    world.audit.assert_not_awaited()
    assert world.denied.called is (user is not None)  # the route's own role_denied record


@pytest.mark.parametrize("args", _COMMANDS)
async def test_without_a_request_there_is_no_caller(world, args):
    result = await _run(args, None)

    assert (result.success, result.content) == (False, NO_CALLER)
    assert _names(world) == {"kept"}


async def test_the_command_handler_has_no_caller_of_its_own(world):
    result = await SlashCommandHandler().execute("/secrets delete kept", chat_id="chat-1")

    assert (result.success, result.content) == (False, NO_CALLER)
    assert _names(world) == {"kept"}


@pytest.mark.parametrize("args", ["list", "show kept", "delete kept", "transfer kept to-general"])
async def test_an_unreadable_store_is_a_fixed_failure(world, args):
    with open(world.manager.secrets_file, "w", encoding="utf-8") as handle:
        handle.write("not json")
    world.manager._invalidate_cache()

    result = await _run(args, _request())

    assert result.success is False
    assert "server log" in result.content


async def test_a_delete_whose_record_cannot_be_written_deletes_nothing(world, monkeypatch):
    monkeypatch.setattr(secrets_api, "audit_secret_op", secrets_audit.audit_secret_op)
    monkeypatch.setattr(secrets_audit, "_secret_event", AsyncMock())
    monkeypatch.setattr(secrets_audit, "record_audit_attempt", AsyncMock(side_effect=attempt_unrecorded()))
    monkeypatch.setattr(secrets_audit, "audit_log", AsyncMock(return_value=False))

    result = await _run("delete kept", _request())

    assert result.success is False
    assert "could not be deleted" in result.content
    assert _names(world) == {"kept"}
    world.record.assert_not_called()


async def test_two_secrets_of_one_name_are_not_chosen_between(world, monkeypatch):
    twins = [{"id": "a", "name": "kept"}, {"id": "b", "name": "kept"}]
    monkeypatch.setattr(world.manager, "list_secrets", lambda **_kwargs: twins)
    delete = MagicMock()
    monkeypatch.setattr(world.manager, "delete_secret", delete)

    result = await _run("delete kept", _request())

    assert result.success is False
    assert "Secrets page" in result.content
    delete.assert_not_called()


@pytest.mark.parametrize(
    "typed, stored",
    [
        (f"/secrets add db password {_VALUE}", "/secrets add db password **********"),
        (f"/secret ADD db ssh_key line one\n{_VALUE}", "/secrets ADD db ssh_key **********"),
        (f"/secrets add {_VALUE}", "/secrets add **********"),
        (f"/secrets add db {_VALUE} password", "/secrets add **********"),
        (f"/secrets {_VALUE}", "/secrets **********"),
        (f"/secrets show db {_VALUE}", "/secrets show db **********"),
        ("/secrets transfer db to-general", "/secrets transfer db to-general"),
        ("add this to my secrets", "add this to my secrets"),
    ],
)
def test_the_stored_form_of_a_command_carries_no_value(typed, stored):
    assert masked_chat_text(typed) == stored


async def _chat_turn(message, auth_scope):
    """A turn of the chat workflow; the stand-in has no graph, so a turn that reached one would fail."""
    manager = SimpleNamespace(_persist_user_message=AsyncMock())
    stream = ChatWorkflowManager.process_message_stream(manager, "chat-1", message, auth_scope=auth_scope)
    replies = [reply async for reply in stream]
    return manager._persist_user_message.await_args.args[1], replies


@pytest.fixture
def history(monkeypatch):
    add = AsyncMock()
    monkeypatch.setattr("chat_history.ChatHistoryManager", lambda: SimpleNamespace(add_message=add))
    return add


async def test_a_chat_turn_acts_as_its_request_and_stores_no_value(world, history):
    request = _request()
    scope = await attach_scope(_ADMIN, "chat-1", request, None)
    assert scope[HTTP_REQUEST_SCOPE_KEY] is request

    stored, replies = await _chat_turn(f"/secrets add db password {_VALUE}", scope)

    assert replies[0].metadata["success"] is True
    assert "db" in _names(world)
    assert _VALUE not in stored + replies[0].content + history.await_args.kwargs["text"]


async def test_a_chat_turn_with_no_request_is_refused(world, history):
    _stored, replies = await _chat_turn("/secrets delete kept", {"user_id": "u-root"})

    assert replies[0].content == NO_CALLER
    assert _names(world) == {"kept"}
