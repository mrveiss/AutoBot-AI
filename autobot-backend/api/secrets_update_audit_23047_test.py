# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A rotate's ``attempted`` and ``completed`` UPDATE audit rows name the same secret, in every store (#23047).

The name is read by metadata-only lookups (never decrypting), injected into ``attempted_secret_name``.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from api import secrets as secrets_module
from api.secrets_system_vault_17731_test import _SECRET_ID, client_and_vault  # noqa: F401 -- fixture
from api.secrets_update_audit import attempted_secret_name


def _request(**fields):
    return SimpleNamespace(**{"name": None, "value": "new", "credentials": None, **fields})


async def _name(request, *, legacy=(), vault=None, connector=None) -> str:
    return await attempted_secret_name(
        "sid",
        request,
        None,
        "owner",
        lambda _chat: list(legacy),
        AsyncMock(return_value=vault),
        AsyncMock(return_value=connector),
    )


@pytest.mark.asyncio
async def test_a_value_only_rotate_names_a_legacy_secret():
    assert await _name(_request(), legacy=[{"id": "sid", "name": "legacy-name"}]) == "legacy-name"


@pytest.mark.asyncio
async def test_a_value_only_rotate_names_a_system_vault_secret():
    assert await _name(_request(), vault="vault-key") == "vault-key"


@pytest.mark.asyncio
async def test_a_credentials_rotate_names_a_connector_secret():
    assert await _name(_request(value=None, credentials={"t": "x"}), connector="conn-name") == "conn-name"


@pytest.mark.asyncio
async def test_the_connector_store_is_not_read_for_a_value_rotate():
    connector = AsyncMock(return_value="conn-name")
    name = await attempted_secret_name(
        "sid", _request(), None, "o", lambda _c: [], AsyncMock(return_value=None), connector
    )
    assert name == "" and connector.await_count == 0


@pytest.mark.asyncio
async def test_a_rename_names_the_stored_name_on_the_attempt():
    request = _request(name="new-name")
    assert await _name(request, legacy=[{"id": "sid", "name": "old-name"}]) == "old-name"


@pytest.mark.asyncio
async def test_a_failed_lookup_falls_back_to_the_request_name():
    def boom(_chat):
        raise RuntimeError("store unreadable")

    name = await attempted_secret_name("sid", _request(name="given"), None, "o", boom)
    assert name == "given"


@pytest.fixture
def api(client_and_vault):  # noqa: F811
    return client_and_vault()


def _rows() -> list[tuple]:
    """Every UPDATE record the route wrote, in order: (result, details)."""
    return [
        (c.args[3] if len(c.args) > 3 else "success", c.kwargs)
        for c in secrets_module.audit_secret_op.await_args_list
        if c.args[0] == "UPDATE"
    ]


def test_an_undecryptable_stored_value_still_yields_its_name_and_is_never_decrypted(api) -> None:
    client, _ = api
    manager = secrets_module.get_secrets_manager()
    manager.list_secrets.return_value = [{"id": "legacy-1", "name": "legacy-name", "has_value": True}]
    manager.get_secret.side_effect = RuntimeError("cannot decrypt")
    manager.update_secret.return_value = SimpleNamespace(model_dump=lambda mode: {"name": "legacy-name"})

    assert client.put("/api/secrets/legacy-1", json={"value": "new"}).status_code == 200

    (attempted, a_kw), (_done, c_kw) = _rows()[0], _rows()[-1]
    assert attempted == "attempted" and a_kw["name"] == c_kw["name"] == "legacy-name"
    manager.get_secret.assert_not_called()


def test_a_cross_chat_rotate_is_refused_with_the_attempt_and_the_denial_recorded(api) -> None:
    client, _ = api
    manager = secrets_module.get_secrets_manager()
    manager.list_secrets.return_value = []  # the chat scope hides the secret from the caller
    manager.update_secret.side_effect = PermissionError("Access denied: Chat-scoped secret from different chat")

    response = client.put("/api/secrets/legacy-1?chat_id=other", json={"value": "new", "name": "asked"})

    assert response.status_code == 403
    rows = _rows()
    assert [r[0] for r in rows] == ["attempted", "denied"]
    assert rows[0][1]["name"] == "asked" and rows[1][1]["reason"] == "permission_denied"


def _connector_service(tmp_path, owner="owner", name="conn-name"):
    """A real SecretsService database holding one active row (no encrypted value is ever read back)."""
    import sqlite3

    from cryptography.fernet import Fernet

    from services.secrets_service import SecretsService

    service = SecretsService(db_path=str(tmp_path / "s.db"), encryption_key=Fernet.generate_key().decode())
    conn = sqlite3.connect(service.db_path)
    conn.execute(
        "INSERT INTO secrets (id, name, secret_type, encrypted_value, scope, created_at, updated_at, created_by)"
        " VALUES ('sid', ?, 'api_key', 'ciphertext', 'general', 'now', 'now', ?)",
        (name, owner),
    )
    conn.commit()
    conn.close()
    return service


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stored_owner, secret_id, expected",
    [("owner", "sid", "conn-name"), ("someone-else", "sid", None), (None, "sid", None), ("owner", "other-id", None)],
)
async def test_the_real_connector_lookup_names_only_the_owners_row(
    tmp_path, monkeypatch, stored_owner, secret_id, expected
):
    from api import secrets_update_audit as audit

    monkeypatch.setattr(audit, "get_secrets_service", lambda: _connector_service(tmp_path, stored_owner))
    assert await audit.owned_connector_secret_name(secret_id, "owner") == expected


def test_a_value_only_rotate_of_a_system_vault_secret_names_it_on_both_rows(api, monkeypatch) -> None:
    from unittest.mock import MagicMock

    client, vault = api
    secrets_module.get_secrets_manager().list_secrets.return_value = []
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

    rows = _rows()
    assert rows[0][1]["name"] == rows[-1][1]["name"] == "vault-key"
    assert rows[0][1]["phase"] == "before_write" and rows[-1][1]["phase"] == "completed"


def test_a_credentials_only_rotate_of_a_connector_secret_names_it_on_both_rows(api, monkeypatch, tmp_path) -> None:
    from api import secrets_system_vault
    from api import secrets_update_audit as audit

    client, _ = api
    secrets_module.get_secrets_manager().list_secrets.return_value = []
    monkeypatch.setattr(secrets_system_vault, "_coordinator_or_none", lambda: None)
    service = _connector_service(tmp_path, owner="admin-user")
    monkeypatch.setattr(audit, "get_secrets_service", lambda: service)
    monkeypatch.setattr(secrets_module, "get_secrets_service", lambda: service)
    monkeypatch.setattr(secrets_module, "get_credential_store", lambda: SimpleNamespace(rotate=AsyncMock()))
    monkeypatch.setattr(
        secrets_module, "remember_actor", lambda _r, _u: "admin-user"
    )  # the owner the connector row records

    response = client.put("/api/secrets/sid", json={"credentials": {"token": "t"}})

    assert response.status_code == 200
    rows = _rows()
    assert rows[0][1]["name"] == rows[-1][1]["name"] == "conn-name"


# --- #22190: a refused rotating UPDATE leaves its attempt an outcome row ---------------------------------------


def _update_records() -> list[tuple]:
    """The (result, reason) of each UPDATE record the route wrote after its ``attempted`` one."""
    calls = secrets_module.audit_secret_op.await_args_list
    updates = [c for c in calls if c.args[0] == "UPDATE"]
    return [(c.args[3] if len(c.args) > 3 else "success", c.kwargs.get("reason")) for c in updates]


def test_a_system_secret_rotate_refused_by_the_vault_records_a_denied_outcome(api, monkeypatch):
    """AC2: the vault's 503 (``HTTPException``) is re-raised, and the trail still ends in an outcome."""
    from api import secrets_system_vault

    client, _ = api
    monkeypatch.setattr(secrets_system_vault, "_coordinator_or_none", lambda: None)

    assert client.put(f"/api/secrets/{_SECRET_ID}", json={"value": "x"}).status_code == 503

    assert _update_records() == [("attempted", None), ("denied", "http_503")]


def test_a_rotate_of_an_unknown_secret_records_one_not_found_outcome(api):
    client, _ = api

    assert client.put("/api/secrets/does-not-exist", json={"value": "x"}).status_code == 404

    assert _update_records() == [("attempted", None), ("failed", "not_found")]


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (404, ("failed", "not_found")),
        (409, ("denied", "conflict")),
        (503, ("denied", "http_503")),
        (500, ("failed", "http_500")),
        (502, ("failed", "http_502")),
        (403, ("denied", "http_403")),
    ],
)
def test_an_update_refusal_is_recorded_with_the_update_mapping_not_the_delete_one(status, expected):
    """#22190: a 409 on an update is a conflict (not ``has_dependents``) and a 5xx other than 503 is ``failed``."""
    from fastapi import HTTPException

    from api.secrets_update_audit import update_outcome_for

    assert update_outcome_for(HTTPException(status_code=status)) == expected
