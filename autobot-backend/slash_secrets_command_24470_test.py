# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The chat's ``/secrets`` commands follow the Secrets routes' rules (#24470).

The real routes run over a real file store in a temporary directory, and the real admin gate judges the request:
the suite's ``auth_middleware`` is a stub that admits everyone, so the commands are given the real module's gate.
Replaced: who the request names, the audit writers, the rate limit and the stores that need a database.
"""

from __future__ import annotations

import asyncio
import logging
import string
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException
from starlette.requests import Request

from api import chat as chat_api
from api import chat_streaming
from api import secrets as secrets_api
from api import secrets_audit
from api.chat_streaming import attach_scope
from chat_workflow.manager import ChatWorkflowManager
from chat_workflow.slash_turn import HTTP_REQUEST_SCOPE_KEY
from security.chat_message_safety import scan_chat_message
from services.audit.outcome import attempt_unrecorded
from slash_command_handler import SlashCommandHandler
from slash_secrets_command import NO_CALLER, NOT_ADMIN, SecretsCommand, masked_chat_text
from tests.conftest import load_real_auth_middleware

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
    real = load_real_auth_middleware()
    monkeypatch.setattr(real, "get_auth_middleware", lambda: middleware)
    monkeypatch.setattr("slash_secrets_command.check_admin_permission", real.check_admin_permission)
    monkeypatch.setattr("auth_rbac.audit_role_denied", denied)
    for name, stand_in in {
        "get_secrets_manager": lambda: manager,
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
    monkeypatch.setattr("api.secrets_delete_outcome.audit_secret_op", audit)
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
    monkeypatch.setattr("api.secrets_delete_outcome.audit_secret_op", secrets_audit.audit_secret_op)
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
    "typed, named, stored",
    [
        (f"/secrets add db password {_VALUE}", True, "/secrets add db password **********"),
        (f"/secrets add db password {_VALUE}", False, "/secrets add **********"),
        (f"/secret ADD db ssh_key line one\n{_VALUE}", True, "/secrets ADD db ssh_key **********"),
        (f"/secret ADD db ssh_key line one\n{_VALUE}", False, "/secrets ADD **********"),
        (f"/secrets add {_VALUE}", False, "/secrets add **********"),
        (f"/secrets add db {_VALUE} password", False, "/secrets add **********"),
        (f"/secrets {_VALUE}", False, "/secrets **********"),
        (f"/secrets show {_VALUE}", False, "/secrets show **********"),
        ("/secrets transfer db to-general", False, "/secrets transfer **********"),
        ("/secrets list", False, "/secrets list"),
        ("add this to my secrets", False, "add this to my secrets"),
    ],
)
def test_the_stored_form_of_a_command_carries_no_value(typed, named, stored):
    assert masked_chat_text(typed, named) == stored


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


@pytest.mark.parametrize(
    "typed, stored",
    [
        ("/secrets show kept", "/secrets show kept"),
        (f"/secrets show kept {_VALUE}", "/secrets show **********"),
        (f"/secrets show {_VALUE}", "/secrets show **********"),
        (f"/secrets delete {_VALUE}", "/secrets delete **********"),
        (f"/secrets transfer {_VALUE} to-general", "/secrets transfer **********"),
        ("/secrets transfer kept to-general", "/secrets transfer kept to-general"),
        (f"/secrets transfer kept {_VALUE}", "/secrets transfer kept **********"),
        (f"/secrets add bad/name password {_VALUE}", "/secrets add **********"),
    ],
)
async def test_a_word_that_is_no_secrets_name_is_neither_stored_nor_repeated(world, history, typed, stored):
    text, replies = await _chat_turn(typed, {HTTP_REQUEST_SCOPE_KEY: _request()})

    assert text == stored
    if _VALUE in typed:
        assert _VALUE not in replies[0].content


def _scan_changes() -> str:
    """Forty distinct letters and digits: the content scan replaces it with a hash."""
    return (string.ascii_letters + string.digits)[:40]


def _scan_refuses() -> str:
    """The shape of an API key: the content scan answers it with a 400."""
    return "sk" + "-" + "a1B2" * 10


@pytest.fixture
def chat_routes(monkeypatch, world, history):
    """Both chat routes that run commands, over the real workflow stream; returns what each stores as typed."""
    persist = AsyncMock()
    stand_in = SimpleNamespace(_persist_user_message=persist)
    manager = SimpleNamespace(
        process_message_stream=partial(ChatWorkflowManager.process_message_stream, stand_in),
    )
    session = SimpleNamespace(get_session=AsyncMock(return_value={}))
    monkeypatch.setattr(chat_api, "get_chat_history_manager", lambda _request: session)
    monkeypatch.setattr(chat_api, "get_chat_workflow_manager", AsyncMock(return_value=manager))
    monkeypatch.setattr(chat_api, "validate_chat_ownership", AsyncMock(return_value={}))
    return persist


async def _send(route: str, message: str) -> str:
    if route == "message":
        response = await chat_api.send_chat_message_by_id(
            "chat-1", current_user=_ADMIN, request_data={"message": message}, request=_request(), ownership={}
        )
    else:
        response = await chat_api.send_direct_chat_response(
            current_user=_ADMIN, request=_request(), message=message, chat_id="chat-1", remember_choice=False
        )
    return "".join([str(chunk) async for chunk in response.body_iterator])


@pytest.mark.parametrize("route", ["message", "direct"])
@pytest.mark.parametrize("make", [_scan_changes, _scan_refuses], ids=["scan-changes", "scan-refuses"])
async def test_a_chat_route_passes_the_command_as_typed(chat_routes, world, history, route, make):
    value = make()
    typed = f"/secrets add token token {value}"
    try:  # the control: the scan does not leave this text alone
        assert scan_chat_message(typed, "chat-1") != typed
    except HTTPException as refused:
        assert refused.status_code == 400

    sent = await _send(route, typed)

    added = next(entry for entry in world.manager.list_secrets(chat_id="chat-1") if entry["name"] == "token")
    assert world.manager.get_secret(added["id"], chat_id="chat-1")["value"] == value
    assert chat_routes.await_args.args[1] == "/secrets add token token **********"
    assert value not in sent + history.await_args.kwargs["text"]


@pytest.mark.parametrize("route", ["message", "direct"])
async def test_no_log_line_of_a_chat_route_carries_the_value(chat_routes, caplog, route):
    caplog.set_level(logging.DEBUG, logger=chat_streaming.logger.name)  # the logger's own level is INFO
    value = _scan_changes()

    await _send(route, f"/secrets add t token {value}")

    assert value[:8] not in caplog.text  # a prefix: the line is cut at 50 characters
    if route == "message":
        assert "/secrets add **********"[:50] in caplog.text


async def test_a_turn_cancelled_during_the_command_still_leaves_its_masked_line(monkeypatch):
    monkeypatch.setattr(SecretsCommand, "execute", AsyncMock(side_effect=asyncio.CancelledError))
    persist = AsyncMock()
    stand_in = SimpleNamespace(_persist_user_message=persist)
    stream = ChatWorkflowManager.process_message_stream(stand_in, "chat-1", f"/secrets add db password {_VALUE}")

    with pytest.raises(asyncio.CancelledError):
        await anext(stream)

    assert persist.await_args.args == ("chat-1", "/secrets add **********")
