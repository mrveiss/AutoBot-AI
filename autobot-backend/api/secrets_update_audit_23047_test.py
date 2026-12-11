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
from api.secrets_system_vault_17731_test import client_and_vault  # noqa: F401 -- fixture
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
    manager = secrets_module.secrets_manager
    manager.list_secrets.return_value = [{"id": "legacy-1", "name": "legacy-name", "has_value": True}]
    manager.get_secret.side_effect = RuntimeError("cannot decrypt")
    manager.update_secret.return_value = SimpleNamespace(model_dump=lambda mode: {"name": "legacy-name"})

    assert client.put("/api/secrets/legacy-1", json={"value": "new"}).status_code == 200

    (attempted, a_kw), (_done, c_kw) = _rows()[0], _rows()[-1]
    assert attempted == "attempted" and a_kw["name"] == c_kw["name"] == "legacy-name"
    manager.get_secret.assert_not_called()


def test_a_cross_chat_rotate_is_refused_with_the_attempt_and_the_denial_recorded(api) -> None:
    client, _ = api
    manager = secrets_module.secrets_manager
    manager.list_secrets.return_value = []  # the chat scope hides the secret from the caller
    manager.update_secret.side_effect = PermissionError("Access denied: Chat-scoped secret from different chat")

    response = client.put("/api/secrets/legacy-1?chat_id=other", json={"value": "new", "name": "asked"})

    assert response.status_code == 403
    rows = _rows()
    assert [r[0] for r in rows] == ["attempted", "denied"]
    assert rows[0][1]["name"] == "asked" and rows[1][1]["reason"] == "permission_denied"
