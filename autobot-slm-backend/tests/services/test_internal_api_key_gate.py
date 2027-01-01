# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#11450: machine-to-machine gate for the agent control plane.

``require_service_management_or_internal`` must let the node agent through on a
valid AUTOBOT_INTERNAL_API_KEY (no user JWT), while 401'ing anonymous callers
and otherwise falling back to the human path: an admin session that holds
service.management.

The suite's conftest stubs ``services.auth``, so the REAL module is loaded by the
shared loader and its gate is called over HTTP. Revocation (a database read) and
the deny record are stood in for.
"""

from __future__ import annotations

import secrets
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))
from _real_auth_import import load_real_auth  # noqa: E402

_KEY = "a" * 64


@pytest.fixture(scope="module")
def auth():
    return load_real_auth(secrets.token_hex(32))


@pytest.fixture(autouse=True)
def _key_set_and_no_store(auth, monkeypatch):
    monkeypatch.setenv("AUTOBOT_INTERNAL_API_KEY", _KEY)
    with (
        patch.object(auth, "is_jti_revoked", AsyncMock(return_value=False)),
        patch.object(auth, "is_token_revoked_by_password_change", AsyncMock(return_value=False)),
        patch.object(auth._permission_gate, "_wire_rbac", lambda: None),
        patch("autobot_shared.auth.permission_gate.audit_permission_denied", AsyncMock()),
    ):
        yield


def _get(auth, headers: dict):
    """GET a route behind the real gate; it answers with what the gate handed it."""
    import fastapi
    from fastapi.testclient import TestClient

    app = fastapi.FastAPI()

    @app.get("/agent")
    def agent(caller: dict = fastapi.Depends(auth.require_service_management_or_internal)):
        return caller

    return TestClient(app).get("/agent", headers=headers)


def _bearer(auth, role: str) -> dict:
    """An admin session whose ``role`` claim is *role*: past the session check, judged by permission."""
    token = auth.auth_service.create_access_token(data={"sub": "someone", "admin": True, "role": role})
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# key check
# ---------------------------------------------------------------------------


def test_verify_rejects_when_key_unset(auth, monkeypatch):
    monkeypatch.delenv("AUTOBOT_INTERNAL_API_KEY")
    assert auth.verify_internal_api_key(_KEY) is False
    assert _get(auth, {"X-Internal-API-Key": _KEY}).status_code == 401


def test_verify_rejects_none_even_when_configured(auth):
    assert auth.verify_internal_api_key(None) is False


def test_verify_rejects_wrong_key(auth):
    assert auth.verify_internal_api_key("b" * 64) is False


def test_verify_accepts_matching_key(auth):
    assert auth.verify_internal_api_key(_KEY) is True


# ---------------------------------------------------------------------------
# gate decision
# ---------------------------------------------------------------------------


def test_gate_accepts_valid_internal_key(auth):
    response = _get(auth, {"X-Internal-API-Key": _KEY})
    assert response.status_code == 200, response.text
    assert response.json() == {"internal_service": True, "role": "service"}  # no user check ran


def test_gate_rejects_anonymous_without_key_or_bearer(auth):
    assert _get(auth, {}).status_code == 401


def test_gate_wrong_key_falls_through_to_user_permission(auth):
    wrong = {"X-Internal-API-Key": "b" * 64}
    assert _get(auth, wrong).status_code == 401  # wrong key and no session

    permitted = _get(auth, {**wrong, **_bearer(auth, "admin")})
    assert permitted.status_code == 200, permitted.text
    assert permitted.json()["sub"] == "someone"

    refused = _get(auth, {**wrong, **_bearer(auth, "user")})
    assert refused.status_code == 403, refused.text
    assert "service.management" in refused.json()["detail"]
