# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#17813: which provider keys the main backend's System vault holds, answered to administrators only.

The route runs over HTTP behind the REAL ``require_permission`` of ``services/auth.py`` with real tokens; only the
vault listing, revocation (Redis) and the deny audit are stood in for.
"""

import secrets
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import fastapi
import pytest
from _slm_secrets_route_loader import load_secrets_route  # tests/ is on sys.path via tests/conftest.py
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _real_auth_import import load_real_auth  # noqa: E402

from autobot_shared.auth.permissions import Role  # noqa: E402
from autobot_shared.llm_provider_key_names import LLM_PROVIDER_KEY_NAMES  # noqa: E402

_auth = load_real_auth(secrets.token_hex(32))
_routes = load_secrets_route("_secrets_provider_keys_17813", require_permission=_auth.require_permission)
_PATH = "/secrets/provider-keys/status"
_HELD = "OPENAI_API_KEY"


@pytest.fixture(autouse=True)
def _no_redis_no_db():
    with (
        patch.object(_auth, "is_jti_revoked", AsyncMock(return_value=False)),
        patch.object(_auth, "is_token_revoked_by_password_change", AsyncMock(return_value=False)),
        patch.object(_auth._permission_gate, "_wire_rbac", lambda: None),
        patch("autobot_shared.auth.permission_gate.audit_permission_denied", AsyncMock()),
    ):
        yield


def _vault(monkeypatch, listing: AsyncMock) -> AsyncMock:
    monkeypatch.setattr(_routes, "vault_client", SimpleNamespace(vault_list=listing))
    return listing


def _get(role: Role = Role.ADMIN, admin: bool = True):
    app = fastapi.FastAPI()
    app.include_router(_routes.router)
    token = _auth.auth_service.create_access_token(data={"sub": "someone", "admin": admin, "role": role.value})
    return TestClient(app).get(_PATH, headers={"Authorization": f"Bearer {token}"})


def test_a_stored_name_is_stored_and_the_others_are_not(monkeypatch) -> None:
    rows = [{"name": _HELD, "type": "api_key"}, {"name": "someone_elses_entry", "type": "system-secret"}]
    _vault(monkeypatch, AsyncMock(return_value=rows))

    response = _get()

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["vault_readable"] is True
    assert {key["name"]: key["stored"] for key in body["keys"]} == {n: n == _HELD for n in LLM_PROVIDER_KEY_NAMES}
    assert "someone_elses_entry" not in response.text  # only the known names are answered for


@pytest.mark.parametrize("failure", [_routes.VaultClientError("refused"), TimeoutError()], ids=["refused", "slow"])
def test_an_unreadable_vault_is_its_own_state_not_missing_keys(monkeypatch, failure) -> None:
    _vault(monkeypatch, AsyncMock(side_effect=failure))

    response = _get()

    assert response.status_code == 200, response.text
    assert response.json() == {"vault_readable": False, "keys": []}


def test_a_caller_who_is_not_an_administrator_is_refused_before_the_vault_is_asked(monkeypatch) -> None:
    listing = _vault(monkeypatch, AsyncMock(return_value=[]))

    response = _get(role=Role.USER, admin=False)

    assert response.status_code == 403, response.text
    listing.assert_not_awaited()
