# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23307: a Slack user token stored through the real ``POST /api/secrets/`` connector-bridged branch reaches the
account picker and the verifier's token read, and only its creator sees or loads it.

The route runs for real, admin gate included (the gate is the ``check_admin_permission`` dependency, overridden to
admit or refuse), with the owner taken from the authenticated principal. Only the storage boundary is replaced: a real
``SecretsService`` over a throwaway SQLite file under the real ``ConnectorCredentialStore``. The chain runs twice:
with the vault flags off, and with the production defaults (flags on).

Both parametrizations exercise ONLY the SQLite-fallback path: with no root key configured the vault mirror is a no-op
and ``load_imported_credential`` returns None, so every read is served from SQLite. The vault-first read and the
envelope mirror (including a same-name second credential being skipped, which per-token connector ids avoid) are
covered only by ``tests/migrations/test_credential_mirror.py`` (Postgres); nothing here proves them.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import api.secrets as secrets_api
import api.session_remote_approval as route
from auth_middleware import get_current_user
from knowledge.connectors.credential_store import VAULT_READ_ENV, VAULT_WRITE_ENV, ConnectorCredentialStore
from services import secret_binding
from services import slack_identity as identity_module
from services.secrets_service import SecretsService

TOKEN = "xoxp-1-2-3"
ME, OTHER = "me", "someone-else"
_NO_ROOT_KEY = "AUTOBOT_SECRETS_ROOT_KEY"


def _refuse_non_admin():
    raise HTTPException(status_code=403, detail="Admin access required")


@pytest.fixture(params=["flags-off", "flags-default"])
def stores(request, tmp_path, monkeypatch):
    for flag in (VAULT_READ_ENV, VAULT_WRITE_ENV):
        if request.param == "flags-off":
            monkeypatch.setenv(flag, "false")
        else:
            monkeypatch.delenv(flag, raising=False)
    monkeypatch.delenv(_NO_ROOT_KEY, raising=False)
    service = SecretsService(db_path=str(tmp_path / "secrets.db"), encryption_key=Fernet.generate_key().decode())
    credential_store = ConnectorCredentialStore(service)
    monkeypatch.setattr(secrets_api, "get_credential_store", lambda: credential_store)
    monkeypatch.setattr(route, "get_secrets_service", lambda: service)
    monkeypatch.setattr(secret_binding, "get_secrets_service", lambda: service)
    monkeypatch.setattr(secret_binding, "served_vault_stamp", AsyncMock(return_value=""))
    monkeypatch.setattr(identity_module, "get_credential_store", lambda: credential_store)
    monkeypatch.setattr(secrets_api, "audit_secret_op", AsyncMock())
    monkeypatch.setattr(secrets_api, "audit_record", MagicMock())
    monkeypatch.setattr(secrets_api, "check_rate_limit", AsyncMock())
    return service


def _client(monkeypatch, user_id: str, admin: bool = True) -> TestClient:
    monkeypatch.setattr(
        secrets_api,
        "get_auth_middleware",
        lambda: SimpleNamespace(get_user_from_request=lambda _r: {"user_id": user_id}),
    )
    app = FastAPI()
    app.include_router(secrets_api.router, prefix="/api/secrets")
    app.include_router(route.router, prefix="/api")

    async def _user():
        return {"user_id": user_id}

    app.dependency_overrides[get_current_user] = _user
    app.dependency_overrides[secrets_api.check_admin_permission] = (lambda: True) if admin else _refuse_non_admin
    return TestClient(app, raise_server_exceptions=False)


def _post_slack_token(client: TestClient):
    return client.post("/api/secrets/", json=_slack_body())


def _accounts(client: TestClient) -> list:
    return client.get("/api/chat/remote-approval/accounts").json()["data"]["accounts"]


def test_a_slack_token_posted_by_an_admin_is_listed_for_its_creator_and_absent_for_anyone_else(stores, monkeypatch):
    created = _post_slack_token(_client(monkeypatch, ME))
    assert created.status_code == 201 and TOKEN not in created.text
    secret_id = created.json()["secret"]["id"]
    assert [a["id"] for a in _accounts(_client(monkeypatch, ME))] == [secret_id]
    assert _accounts(_client(monkeypatch, OTHER)) == []


@pytest.mark.asyncio
async def test_the_verifiers_token_read_loads_the_posted_token_for_its_owner_only(stores, monkeypatch):
    secret_id = _post_slack_token(_client(monkeypatch, ME)).json()["secret"]["id"]
    assert await identity_module._read_token(ME, secret_id) == TOKEN
    assert await identity_module._read_token(OTHER, secret_id) is None
    assert await secret_binding.secret_version(ME, secret_id)
    assert await secret_binding.secret_version(OTHER, secret_id) is None


def test_the_owner_comes_from_the_principal_not_the_body(stores, monkeypatch):
    client = _client(monkeypatch, ME)
    body = {**_slack_body(), "owner_id": OTHER}
    assert client.post("/api/secrets/", json=body).status_code == 201
    assert len(_accounts(client)) == 1
    assert _accounts(_client(monkeypatch, OTHER)) == []


def test_a_non_admin_is_refused_and_nothing_is_stored(stores, monkeypatch):
    assert _post_slack_token(_client(monkeypatch, ME, admin=False)).status_code == 403
    assert _accounts(_client(monkeypatch, ME)) == []


def test_two_tokens_of_one_admin_are_two_distinct_stored_secrets(stores, monkeypatch):
    client = _client(monkeypatch, ME)
    for suffix in ("1", "2"):
        body = {**_slack_body(), "connector_id": f"slack:7c0f2f0e-0000-4000-8000-00000000000{suffix}"}
        assert client.post("/api/secrets/", json=body).status_code == 201
    accounts = _accounts(client)
    assert len({a["id"] for a in accounts}) == 2 and len({a["name"] for a in accounts}) == 2


def _slack_body() -> dict:
    return {
        "name": "slack-user-token",
        "type": "token",
        "scope": "general",
        "connector_id": "slack:7c0f2f0e-0000-4000-8000-000000000001",
        "auth_type": "BearerAuth",
        "credentials": {"token": TOKEN},
    }
