# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The secrets routes and services leave a secret's name and value out of what they answer and log (#21900).

``repo_tests/secret_names_out_of_logs_21900_test.py`` reads every site; these run the ones whose text a caller sees.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from api import secrets as secrets_api
from api import workflow_secrets
from api.infrastructure_host_rules import HOST_REQUIRED_FIELDS, host_fields_detail
from api.schemas_workflows import WorkflowSecretCreateRequest, WorkflowSecretUpdateRequest
from autobot_shared.status_enums import SecretType
from services.secret_names import ReservedSecretNameError
from services.terminal_secrets_service import SessionKeyState, TerminalSecretsService
from services.workflow_secret_service import WorkflowSecretService
from slash_secrets_command import SecretsCommand, _AddSecret, _TransferSecret

_NAME = "BILLING_GATEWAY_LOGIN"
_VALUE = "value-that-must-not-appear"  # nosec B105  # test fixture
_USER = {"sub": "s-1", "username": "alice"}


@pytest.fixture
def routes(monkeypatch):
    """The Secrets routes the chat commands call, over a stand-in store; returns the store (#24470)."""
    manager = MagicMock()
    monkeypatch.setattr(secrets_api, "secrets_manager", manager)
    monkeypatch.setattr(secrets_api, "get_auth_middleware", lambda: MagicMock(get_user_from_request=lambda _r: {}))
    for name in ("audit_secret_op", "check_rate_limit"):
        monkeypatch.setattr(secrets_api, name, AsyncMock())
    monkeypatch.setattr(secrets_api, "list_system_vault_secrets", AsyncMock(return_value=None))
    monkeypatch.setattr("slash_secrets_command.check_admin_permission", AsyncMock(return_value=True))
    return manager


def _refused(svc: MagicMock, call) -> HTTPException:
    with (
        patch.object(workflow_secrets, "_svc", return_value=svc),
        patch.object(workflow_secrets, "audit_secret_op", AsyncMock()),  # its own rows: api/workflow_secrets_audit_test
        pytest.raises(HTTPException) as refused,
    ):
        asyncio.run(call())
    return refused.value


def _update():
    return workflow_secrets.update_workflow_secret(_NAME, WorkflowSecretUpdateRequest(value=_VALUE), MagicMock(), _USER)


def _delete():
    return workflow_secrets.delete_workflow_secret(_NAME, MagicMock(), _USER)


def _create():
    return workflow_secrets.create_workflow_secret(
        WorkflowSecretCreateRequest(name=_NAME, value=_VALUE), MagicMock(), _USER
    )


@pytest.mark.parametrize("call", [_update, _delete])
def test_an_unknown_workflow_secret_is_a_fixed_404(call):
    svc = MagicMock()
    svc.update_secret.return_value = svc.delete_secret.return_value = False

    refused = _refused(svc, call)

    assert (refused.status_code, refused.detail) == (404, "Not found")


@pytest.mark.parametrize(
    "call, method", [(_create, "create_secret"), (_update, "update_secret"), (_delete, "delete_secret")]
)
def test_a_store_failure_is_logged_without_the_name_or_the_value(caplog, call, method):
    svc = MagicMock()
    getattr(svc, method).side_effect = RuntimeError(f"cannot store {_NAME}={_VALUE}")

    refused = _refused(svc, call)

    assert refused.status_code == 500 and _NAME not in refused.detail
    assert "RuntimeError" in caplog.text  # the cause is still there to diagnose
    assert _NAME not in caplog.text and _VALUE not in caplog.text


def test_an_unresolved_reference_is_logged_without_its_name(caplog):
    service = WorkflowSecretService(secrets_service=MagicMock())
    with patch.object(service, "get_secret_value", return_value=None):
        text, _injected = service.resolve_secrets(f"run ${{secrets.{_NAME}}}", "s-1")

    assert _NAME in text  # the token stays in the command, so the step fails visibly
    assert "1 secret reference(s) left in place" in caplog.text and _NAME not in caplog.text


def test_a_key_that_cannot_be_prepared_is_reported_by_its_position(caplog):
    service = TerminalSecretsService(agent_secrets=MagicMock())
    keys = [{"name": "first", "value": "x"}, {"name": _NAME, "value": _VALUE}]
    result = service._make_setup_result("session-1")
    prepare = AsyncMock(side_effect=[MagicMock(), OSError(f"cannot write {_NAME}")])

    with patch.object(service, "_prepare_ssh_key", prepare):
        asyncio.run(service._prepare_session_keys(SessionKeyState(session_id="session-1"), keys, result))

    assert result["errors"] == ["Failed to prepare key 2 of 2"] and result["keys_loaded"] == 1
    assert "OSError" in caplog.text and _NAME not in caplog.text


@pytest.mark.parametrize(
    "raised, reason",
    [
        (ValueError(f"invalid input {_VALUE}"), "Check its name"),
        (RuntimeError(f"cannot store {_NAME}={_VALUE}"), "The reason is in the server log."),
        (ReservedSecretNameError(f"{_NAME} {_VALUE}"), "prefix is reserved"),
        (HTTPException(422, host_fields_detail(list(HOST_REQUIRED_FIELDS))), "missing required field(s): username"),
        (HTTPException(503, f"no store for {_NAME}={_VALUE}"), "The reason is in the server log."),
    ],
)
def test_a_failed_slash_add_answers_a_fixed_text(caplog, routes, raised, reason):
    routes.create_secret.side_effect = raised

    result = asyncio.run(_AddSecret(f"{_NAME} {SecretType.API_KEY.value} {_VALUE}", None, MagicMock()).execute())

    routes.create_secret.assert_called_once()
    assert result.success is False and reason in result.content
    assert "Secrets command failed" in caplog.text
    for text in (result.content, caplog.text):
        assert _VALUE not in text and _NAME not in text


def test_a_failed_slash_transfer_answers_a_fixed_text(caplog, routes):
    routes.list_secrets.return_value = [{"name": _NAME, "id": "secret-1"}]
    routes.transfer_secrets.side_effect = RuntimeError(f"cannot move {_NAME}={_VALUE}")

    result = asyncio.run(_TransferSecret(f"{_NAME} to-general", None, MagicMock()).execute())

    assert result.success is False and "RuntimeError" in caplog.text
    for text in (result.content, caplog.text):
        assert _VALUE not in text and _NAME not in text


def test_a_slash_secrets_command_that_breaks_answers_a_fixed_text(caplog, routes):
    command = SecretsCommand(f"add {_NAME} {SecretType.API_KEY.value} {_VALUE}", None, MagicMock())
    broken = AsyncMock(side_effect=RuntimeError(f"cannot run {_NAME}={_VALUE}"))

    with patch.object(_AddSecret, "run", broken):
        result = asyncio.run(command.execute())

    broken.assert_awaited_once()
    assert result.success is False and "RuntimeError" in caplog.text
    for text in (result.content, caplog.text):
        assert _VALUE not in text and _NAME not in text
