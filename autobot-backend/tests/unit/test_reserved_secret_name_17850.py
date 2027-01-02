# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The ``connector:`` secret-name prefix is reserved for the connector credential writer (#17850)."""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException

from api import envelope_secrets
from api.secrets_delete_outcome import CREATE_REFUSALS, checked_secret_name, error_for
from autobot_shared.secrets_vault import VaultKind, VaultRef
from services import secrets_coordinator
from services.credential_write import CONNECTOR_NAME_PREFIX, connector_secret_name
from services.secret_names import ReservedSecretNameError, is_reserved_secret_name
from services.secrets_coordinator import SecretsCoordinator
from testkit.fresh_secrets_manager import fresh_secrets_manager  # noqa: F401 -- autouse

_NAME = connector_secret_name("c1")
_USER = uuid.uuid4()
_TYPE = "api_key"


@pytest.mark.parametrize(
    "name",
    [
        _NAME,
        "connector:x",
        " Connector:x",
        "CONNECTOR:x",
        "\tconnector:x",
        "ｃｏｎｎｅｃｔｏｒ：x",
    ],
)
def test_reserved_names_including_case_whitespace_and_width_tricks(name):
    assert is_reserved_secret_name(name)


@pytest.mark.parametrize("name", ["my-connector:x", "connectors:x", "connector", "", None, "db-password"])
def test_other_names_are_not_reserved(name):
    assert not is_reserved_secret_name(name)


def test_builder_uses_the_shared_prefix():
    assert connector_secret_name("c1") == f"{CONNECTOR_NAME_PREFIX}c1:auth"


def _coordinator():
    service = MagicMock()
    service.create = AsyncMock()
    return SecretsCoordinator(service=service), service


async def _create(coord, name):
    return await coord.create(
        MagicMock(),
        user_id=_USER,
        permissions=set(),
        owner_vault=VaultRef(VaultKind.USER, str(_USER)),
        name=name,
        secret_type=_TYPE,
        plaintext=b"v",
    )


@pytest.mark.parametrize("name", [_NAME, " Connector:c1:auth"])
async def test_user_create_is_refused_and_writes_nothing(name):
    coord, service = _coordinator()
    with pytest.raises(ReservedSecretNameError):
        await _create(coord, name)
    service.create.assert_not_awaited()


async def test_service_create_is_refused_and_writes_nothing():
    coord, service = _coordinator()
    with pytest.raises(ReservedSecretNameError):
        await coord.service_create(
            MagicMock(),
            owner_vault=VaultRef(VaultKind.SYSTEM),
            name=_NAME,
            secret_type=_TYPE,
            plaintext=b"v",
            service_id="svc",
        )
    service.create.assert_not_awaited()


async def test_ordinary_name_still_creates(monkeypatch):
    coord, service = _coordinator()
    coord._facts = AsyncMock(return_value=MagicMock())
    monkeypatch.setattr(secrets_coordinator, "authorize", lambda *_a, **_k: True)
    await _create(coord, "db-password")
    service.create.assert_awaited_once()


def test_refusal_is_the_fixed_409_through_the_canonical_table():
    assert ReservedSecretNameError in CREATE_REFUSALS
    for exc in (
        envelope_secrets._mapped(ReservedSecretNameError("x")),
        error_for(ReservedSecretNameError("x")),
    ):
        assert exc.status_code == 409
        assert "reserved" in exc.detail


def test_rename_into_the_prefix_is_409_and_other_renames_pass():
    with pytest.raises(HTTPException) as caught:
        checked_secret_name(" Connector:c1:auth")
    assert caught.value.status_code == 409
    assert checked_secret_name("db-password") == "db-password"


_SYSTEM = VaultRef(VaultKind.SYSTEM, None)


def _existing_row_coordinator(monkeypatch):
    """A coordinator whose authorization seams admit everyone, over a mocked service holding a `connector:` row."""
    from models.secret import Secret
    from services import secrets_coordinator as module
    from testkit.fake_async_session import FakeAsyncSession

    row = Secret(
        id=uuid.uuid4(),
        name=_NAME,
        owner_id=_USER,
        scope="user",
        session_id=None,
        team_ids=[],
        shared_with=[],
        sealed_value={"ciphertext": "x", "nonce": "y"},
    )
    service = MagicMock()
    for name in ("read", "rotate_value", "delete"):
        setattr(service, name, AsyncMock(return_value=b"v" if name == "read" else row))
    service.list_for_vaults = AsyncMock(return_value=[row])
    coord = SecretsCoordinator(service=service)
    facts = MagicMock()
    facts.accessible_vaults.return_value = [_SYSTEM]
    monkeypatch.setattr(coord, "_facts", AsyncMock(return_value=facts))
    monkeypatch.setattr(coord, "_owner_vault", AsyncMock(return_value=_SYSTEM))
    monkeypatch.setattr(coord, "_load_maintenance_actor", AsyncMock())
    monkeypatch.setattr(coord, "_require_system_owner", AsyncMock())
    monkeypatch.setattr(coord, "_directly_granted_ids", AsyncMock(return_value=set()))
    monkeypatch.setattr(SecretsCoordinator, "_scope_permits", staticmethod(lambda *a: True))
    monkeypatch.setattr(module, "authorize", lambda *a, **k: True)

    async def run_unaudited(_operation, _secret_id, _actor, run, *, settle=None):
        return await run()

    monkeypatch.setattr(module, "audited_maintenance", run_unaudited)
    return coord, service, FakeAsyncSession(on_get=lambda _model, _pk: row), row


@pytest.mark.parametrize(
    ("method", "service_call"),
    [
        ("read", "read"),
        ("list", "list_for_vaults"),
        ("rotate", "rotate_value"),
        ("delete", "delete"),
        ("maintenance_delete", "delete"),
        ("service_delete", "delete"),
    ],
)
async def test_existing_connector_rows_are_not_gated(monkeypatch, method, service_call):
    """Every op on an existing `connector:` row reaches the service and never raises the name refusal."""
    coord, service, session, row = _existing_row_coordinator(monkeypatch)
    calls = {
        "read": dict(user_id=_USER, permissions=set(), secret_id=row.id),
        "list": dict(user_id=_USER, permissions=set()),
        "rotate": dict(user_id=_USER, permissions=set(), secret_id=row.id, new_plaintext=b"n"),
        "delete": dict(user_id=_USER, permissions=set(), secret_id=row.id),
        "maintenance_delete": dict(actor=MagicMock(), secret_id=row.id),
        "service_delete": dict(secret_id=row.id, vault=_SYSTEM),
    }

    try:
        await getattr(coord, method)(session, **calls[method])
    except ReservedSecretNameError:  # pragma: no cover -- the failure this test exists to catch
        pytest.fail(f"{method} refused an existing connector-named row")

    getattr(service, service_call).assert_awaited_once()


def test_update_request_lets_a_reserved_rename_reach_the_409():
    from api.schemas_system import SecretUpdateRequest

    request = SecretUpdateRequest(name=_NAME)
    with pytest.raises(HTTPException) as caught:
        checked_secret_name(request.name)
    assert caught.value.status_code == 409
    with pytest.raises(ValueError):
        SecretUpdateRequest(name="bad:name")


def test_create_and_update_requests_share_one_reserved_name_rule():
    from api.schemas_system import ChatSecretScope, SecretCreateRequest, SecretUpdateRequest

    created = SecretCreateRequest(name=_NAME, type="api_key", scope=ChatSecretScope.GENERAL, value="v")
    assert created.name == SecretUpdateRequest(name=_NAME).name == _NAME
    with pytest.raises(ValueError):
        SecretCreateRequest(name="bad:name", type="api_key", scope=ChatSecretScope.GENERAL, value="v")


async def test_create_route_answers_a_reserved_name_with_the_fixed_409_and_audits_denied(monkeypatch):
    from api import secrets as secrets_api

    # A plain namespace, not a SecretCreateRequest: the route only reads name before it refuses, and a
    # secret-shaped constructor passed to ``create_secret`` made code scanning link it to the SLM route of that name.
    request = SimpleNamespace(name=_NAME, connector_id=None, visibility=None)
    writer, audit = MagicMock(), AsyncMock()
    monkeypatch.setattr(secrets_api, "check_rate_limit", AsyncMock())
    monkeypatch.setattr(secrets_api, "get_auth_middleware", lambda: MagicMock(get_user_from_request=lambda _r: {}))
    monkeypatch.setattr(secrets_api.get_secrets_manager(), "create_secret", writer)
    monkeypatch.setattr(secrets_api, "audit_secret_op", audit)
    with pytest.raises(HTTPException) as caught:
        await secrets_api.create_secret(request, MagicMock(), True)
    assert caught.value.status_code == 409
    writer.assert_not_called()
    audit.assert_awaited_once()
    assert audit.await_args.args[0] == "CREATE" and audit.await_args.args[3] == "denied"
    assert audit.await_args.kwargs["reason"] == "ReservedSecretNameError"


@pytest.mark.parametrize("name", [_NAME, _NAME.replace("connector", "CONNECTOR")])
async def test_slash_secrets_add_refuses_a_reserved_name_and_writes_nothing(monkeypatch, name):
    from api import secrets as secrets_api
    from api.secrets import SecretsManager
    from slash_secrets_command import _AddSecret

    manager = SecretsManager.__new__(SecretsManager)
    manager.cipher = Fernet(Fernet.generate_key())  # encryption succeeds, so the name check is the only failure
    saved = MagicMock()
    monkeypatch.setattr(manager, "_load_secrets", lambda: {}, raising=False)
    monkeypatch.setattr(manager, "_save_secrets", saved, raising=False)
    monkeypatch.setattr(secrets_api, "get_secrets_manager", lambda: manager)
    monkeypatch.setattr(secrets_api, "check_rate_limit", AsyncMock())
    monkeypatch.setattr(secrets_api, "get_auth_middleware", lambda: MagicMock(get_user_from_request=lambda _r: {}))
    monkeypatch.setattr(secrets_api, "audit_secret_op", AsyncMock())
    result = await _AddSecret(f"{name} api_key sk-test-value", None, MagicMock()).execute()
    assert result.success is False
    assert "prefix is reserved" in result.content
    saved.assert_not_called()
