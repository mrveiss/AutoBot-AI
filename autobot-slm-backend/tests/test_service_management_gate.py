# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Tests for the service.management permission gate (#10198, epic #10193).

Verifies:
- Permission.SERVICE_MANAGEMENT is defined in the canonical enum.
- ADMIN and OPERATOR have the permission; USER/READONLY/ANALYST/EDITOR do not.
- require_service_management, the real dependency from services/auth.py over HTTP:
    * its permission decision: admin/operator claims pass; user, readonly, analyst,
      editor, unknown and missing roles get 403 (the ``admin`` flag grants nothing, #18263)
    * the whole gate with real tokens: only an admin session gets in (#20628)
- Cross-service parity: ROLE_PERMISSIONS grants SERVICE_MANAGEMENT to admin
  and operator only among the named roles.
"""

import secrets
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from autobot_shared.auth.permissions import ROLE_PERMISSIONS, Permission, Role

sys.path.insert(0, str(Path(__file__).resolve().parent / "api"))
from _real_auth_import import load_real_auth  # noqa: E402

_DENIED = "Permission denied: service.management required"

# ---------------------------------------------------------------------------
# 1. Canonical permission is present and correctly placed
# ---------------------------------------------------------------------------


class TestServiceManagementPermissionDefinition:
    def test_service_management_in_permission_enum(self):
        assert hasattr(Permission, "SERVICE_MANAGEMENT")
        assert Permission.SERVICE_MANAGEMENT.value == "service.management"

    def test_admin_has_service_management(self):
        assert Permission.SERVICE_MANAGEMENT in ROLE_PERMISSIONS[Role.ADMIN]

    def test_operator_has_service_management(self):
        assert Permission.SERVICE_MANAGEMENT in ROLE_PERMISSIONS[Role.OPERATOR]

    def test_user_lacks_service_management(self):
        assert Permission.SERVICE_MANAGEMENT not in ROLE_PERMISSIONS[Role.USER]

    def test_readonly_lacks_service_management(self):
        assert Permission.SERVICE_MANAGEMENT not in ROLE_PERMISSIONS[Role.READONLY]

    def test_analyst_lacks_service_management(self):
        assert Permission.SERVICE_MANAGEMENT not in ROLE_PERMISSIONS[Role.ANALYST]

    def test_editor_lacks_service_management(self):
        assert Permission.SERVICE_MANAGEMENT not in ROLE_PERMISSIONS[Role.EDITOR]


# ---------------------------------------------------------------------------
# 2. Role hierarchy consistency
# ---------------------------------------------------------------------------


class TestRoleHierarchyWithServiceManagement:
    def test_admin_is_superset_of_operator(self):
        admin = set(ROLE_PERMISSIONS[Role.ADMIN])
        operator = set(ROLE_PERMISSIONS[Role.OPERATOR])
        assert operator.issubset(admin), f"ADMIN missing: {operator - admin}"

    def test_operator_is_superset_of_user(self):
        operator = set(ROLE_PERMISSIONS[Role.OPERATOR])
        user = set(ROLE_PERMISSIONS[Role.USER])
        assert user.issubset(operator), f"OPERATOR missing: {user - operator}"

    def test_service_management_not_in_user_not_violating_hierarchy(self):
        """USER not having SERVICE_MANAGEMENT is correct — operator is still a superset."""
        user_perms = set(ROLE_PERMISSIONS[Role.USER])
        assert Permission.SERVICE_MANAGEMENT not in user_perms


# ---------------------------------------------------------------------------
# 3. require_service_management, the real dependency
#
# The suite's conftest stubs ``services.auth``, so the real module is loaded by
# the shared loader. Revocation, the deny record and the refused-session record
# (all database writes or reads) are stood in for.
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def auth():
    return load_real_auth(secrets.token_hex(32))


@pytest.fixture()
def _no_store(auth, monkeypatch):
    refused = SimpleNamespace(note_refused_session=AsyncMock())
    monkeypatch.setitem(sys.modules, "services.refused_session_audit", refused)
    with (
        patch.object(auth, "is_jti_revoked", AsyncMock(return_value=False)),
        patch.object(auth, "is_token_revoked_by_password_change", AsyncMock(return_value=False)),
        patch.object(auth._permission_gate, "_wire_rbac", lambda: None),
        patch("autobot_shared.auth.permission_gate.audit_permission_denied", AsyncMock()),
    ):
        yield


def _client(auth):
    import fastapi
    from fastapi.testclient import TestClient

    app = fastapi.FastAPI()
    app.add_api_route("/sm", lambda: {"ok": True}, dependencies=[fastapi.Depends(auth.require_service_management)])
    return TestClient(app)


def _assert_passes(auth, claims: dict) -> None:
    """The permission decision alone: *claims* stand for a session already accepted."""
    client = _client(auth)
    client.app.dependency_overrides[auth.get_current_user] = lambda: claims
    response = client.get("/sm")
    assert response.status_code == 200, response.text


def _assert_denied(auth, claims: dict) -> None:
    client = _client(auth)
    client.app.dependency_overrides[auth.get_current_user] = lambda: claims
    response = client.get("/sm")
    assert (response.status_code, response.json()["detail"]) == (403, _DENIED)


@pytest.mark.usefixtures("_no_store")
class TestRequireServiceManagementLogic:
    def test_admin_role_token_passes(self, auth):
        _assert_passes(auth, {"sub": "a", "role": "admin"})

    def test_operator_role_token_passes(self, auth):
        """The permission decision only; the whole gate refuses an operator (below)."""
        _assert_passes(auth, {"sub": "op", "role": "operator"})

    def test_user_role_token_denied(self, auth):
        _assert_denied(auth, {"sub": "u", "role": "user"})

    def test_readonly_role_token_denied(self, auth):
        _assert_denied(auth, {"sub": "r", "role": "readonly"})

    def test_analyst_role_token_denied(self, auth):
        _assert_denied(auth, {"sub": "an", "role": "analyst"})

    def test_editor_role_token_denied(self, auth):
        _assert_denied(auth, {"sub": "ed", "role": "editor"})

    def test_legacy_admin_flag_without_a_role_is_denied(self, auth):
        """#18263: no fallback from the ``admin`` flag to a role."""
        _assert_denied(auth, {"sub": "legacy_admin", "admin": True})

    def test_legacy_admin_false_denied(self, auth):
        _assert_denied(auth, {"sub": "legacy_user", "admin": False})

    def test_unknown_role_denied(self, auth):
        _assert_denied(auth, {"sub": "attacker", "role": "superadmin_inject"})

    def test_missing_role_and_no_admin_flag_denied(self, auth):
        _assert_denied(auth, {"sub": "nobody"})


@pytest.mark.usefixtures("_no_store")
class TestWholeGateWithRealTokens:
    @staticmethod
    def _get(auth, **claims):
        token = auth.auth_service.create_access_token(data={"sub": "someone", **claims})
        return _client(auth).get("/sm", headers={"Authorization": f"Bearer {token}"})

    def test_an_admin_session_gets_in(self, auth):
        assert self._get(auth, admin=True, role="admin").status_code == 200

    def test_an_operator_session_is_refused(self, auth):
        response = self._get(auth, admin=False, role="operator")
        assert (response.status_code, response.json()["detail"]) == (403, auth.ADMIN_ONLY_DETAIL)

    def test_an_admin_token_without_a_role_is_denied(self, auth):
        response = self._get(auth, admin=True)
        assert (response.status_code, response.json()["detail"]) == (403, _DENIED)

    def test_no_token_is_refused(self, auth):
        assert _client(auth).get("/sm").status_code in (401, 403)
