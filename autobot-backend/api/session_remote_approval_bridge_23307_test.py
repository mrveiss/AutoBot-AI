# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23307: a Slack user token stored through the secrets page's connector-bridged branch reaches the account picker
and the verifier's token read, and only its creator sees or loads it.

Only the storage boundary is replaced: a real ``SecretsService`` over a throwaway SQLite file and the real
``ConnectorCredentialStore`` on top of it. The vault flags are off so the SQLite row is the only copy.
"""

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient

import api.secrets as secrets_api
import api.session_remote_approval as route
from api.schemas_system import SecretCreateRequest
from auth_middleware import get_current_user
from knowledge.connectors.credential_store import VAULT_READ_ENV, VAULT_WRITE_ENV, ConnectorCredentialStore
from services import secret_binding
from services import slack_identity as identity_module
from services.secrets_service import SecretsService

URL = "/api/chat/remote-approval/accounts"
TOKEN = "xoxp-1-2-3"
ME, OTHER = "me", "someone-else"


@pytest.fixture
def stores(tmp_path, monkeypatch):
    monkeypatch.setenv(VAULT_READ_ENV, "false")
    monkeypatch.setenv(VAULT_WRITE_ENV, "false")
    service = SecretsService(db_path=str(tmp_path / "secrets.db"), encryption_key=Fernet.generate_key().decode())
    credential_store = ConnectorCredentialStore(service)
    monkeypatch.setattr(secrets_api, "get_credential_store", lambda: credential_store)
    monkeypatch.setattr(route, "get_secrets_service", lambda: service)
    monkeypatch.setattr(secret_binding, "get_secrets_service", lambda: service)
    monkeypatch.setattr(identity_module, "get_credential_store", lambda: credential_store)
    return service


def _slack_request() -> SecretCreateRequest:
    return SecretCreateRequest(
        name="slack-user-token",
        type="token",
        scope="general",
        connector_id="slack",
        auth_type="BearerAuth",
        credentials={"token": TOKEN},
    )


def _accounts(user_id: str) -> list:
    app = FastAPI()
    app.include_router(route.router, prefix="/api")

    async def _user():
        return {"user_id": user_id}

    app.dependency_overrides[get_current_user] = _user
    return TestClient(app).get(URL).json()["data"]["accounts"]


@pytest.mark.asyncio
async def test_a_bridged_slack_token_is_listed_for_its_creator_and_absent_for_anyone_else(stores):
    created = await secrets_api._create_connector_bridged_secret(_slack_request(), ME)
    assert [a["id"] for a in _accounts(ME)] == [created["id"]]
    assert _accounts(OTHER) == []


@pytest.mark.asyncio
async def test_the_verifiers_token_read_loads_the_bridged_token_for_its_owner_only(stores):
    created = await secrets_api._create_connector_bridged_secret(_slack_request(), ME)
    assert await identity_module._read_token(ME, created["id"]) == TOKEN
    assert await identity_module._read_token(OTHER, created["id"]) is None


@pytest.mark.asyncio
async def test_the_bridged_secret_carries_a_version_the_registration_can_bind_to(stores):
    created = await secrets_api._create_connector_bridged_secret(_slack_request(), ME)
    assert await secret_binding.secret_version(ME, created["id"])
    assert await secret_binding.secret_version(OTHER, created["id"]) is None
