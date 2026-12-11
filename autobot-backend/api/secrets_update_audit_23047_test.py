# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A rotate's ``attempted`` and ``completed`` UPDATE audit rows name the same secret, in every store (#23047)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from api import secrets as secrets_module
from api import secrets_system_vault
from api.secrets_system_vault_17731_test import _SECRET_ID, _FakeVault, client_and_vault  # noqa: F401 -- fixture


@pytest.fixture
def api(client_and_vault):  # noqa: F811
    return client_and_vault()


def _rows(_module) -> dict[str, dict]:
    """The attempted and completed UPDATE rows' kwargs, by phase."""
    rows = {}
    for call in secrets_module.audit_secret_op.await_args_list:
        if call.args[0] == "UPDATE" and "phase" in call.kwargs:
            rows[call.kwargs["phase"]] = call.kwargs
    return rows


def _legacy(secret_name: str, stored: str | None):
    """The legacy store: holds a secret named *stored* (None = not held) and rotates it to *secret_name*."""
    manager = secrets_module.secrets_manager
    manager.get_secret.return_value = {"id": "legacy-1", "name": stored, "value": "x"} if stored else None
    manager.update_secret.return_value = (
        SimpleNamespace(model_dump=lambda mode: {"id": "legacy-1", "name": secret_name}) if stored else None
    )


def test_a_value_only_rotate_of_a_legacy_secret_names_it_on_both_rows(api) -> None:
    client, _ = api
    _legacy("legacy-name", "legacy-name")

    assert client.put("/api/secrets/legacy-1", json={"value": "new"}).status_code == 200

    rows = _rows(secrets_module)
    assert rows["before_write"]["name"] == rows["completed"]["name"] == "legacy-name"


def test_a_value_only_rotate_of_a_system_vault_secret_names_it_on_both_rows(api, monkeypatch) -> None:
    client, vault = api
    _legacy("", None)
    vault.rotate = AsyncMock(
        return_value=SimpleNamespace(id=1, name="vault-key", type="api_key", owner_vault="system", version=2)
    )

    async def _one_session():
        yield MagicMock(
            commit=AsyncMock(),
            execute=AsyncMock(return_value=MagicMock(scalar_one_or_none=MagicMock(return_value="vault-key"))),
        )

    monkeypatch.setattr("llc.deps.get_session", _one_session)

    assert client.put(f"/api/secrets/{_SECRET_ID}", json={"value": "new"}).status_code == 200

    rows = _rows(secrets_module)
    assert rows["before_write"]["name"] == rows["completed"]["name"] == "vault-key"


def test_a_credentials_rotate_of_a_connector_secret_names_it_on_both_rows(api, monkeypatch) -> None:
    client, _ = api
    _legacy("", None)
    monkeypatch.setattr(secrets_system_vault, "_coordinator_or_none", lambda: None)
    monkeypatch.setattr(secrets_module, "get_credential_store", lambda: SimpleNamespace(rotate=AsyncMock()))
    monkeypatch.setattr(secrets_module, "_get_connector_bridged_secret", AsyncMock(return_value={"name": "conn-name"}))

    response = client.put("/api/secrets/conn-1", json={"credentials": {"token": "t"}})

    assert response.status_code == 200
    rows = _rows(secrets_module)
    assert rows["before_write"]["name"] == rows["completed"]["name"] == "conn-name"


def test_a_rename_names_the_old_name_then_the_new(api) -> None:
    client, _ = api
    _legacy("new-name", "old-name")

    assert client.put("/api/secrets/legacy-1", json={"value": "new", "name": "new-name"}).status_code == 200

    rows = _rows(secrets_module)
    assert (rows["before_write"]["name"], rows["completed"]["name"]) == ("old-name", "new-name")


def test_a_failed_name_lookup_never_blocks_the_rotate(api) -> None:
    client, _ = api
    _legacy("legacy-name", "legacy-name")
    secrets_module.secrets_manager.get_secret.side_effect = RuntimeError("store unreadable")

    assert client.put("/api/secrets/legacy-1", json={"value": "new", "name": "legacy-name"}).status_code == 200

    assert _rows(secrets_module)["before_write"]["name"] == "legacy-name"  # the request's own name
