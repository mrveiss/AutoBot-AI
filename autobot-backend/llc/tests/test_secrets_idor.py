# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Auth + IDOR hardening tests for secrets.py routes (GH#12147).

Prior to this fix every handler in llc/api/secrets.py depended only on
``_check_company_access``, which merely asserted that a client-supplied
``X-Agent-Company-Id`` header equaled the ``{company_id}`` path parameter —
no identity verification at all. Any caller could read/write/revoke ANY
company's secrets by setting the header to the target company_id.

Mirrors test_goals_idor.py (GH#12136):
  - no auth at all                     -> 401
  - the old spoofable header alone     -> 401 (no longer a trust anchor)
  - authenticated, cross-tenant access -> 404 (existence disclosure avoided)
  - authenticated, same-tenant access  -> the expected success status
"""

import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from testkit.canonical_gate import unauthenticated_canonical_gate
from user_management.services import TenantContext

_FIXED_USER_ID = uuid.UUID("77777777-7777-7777-7777-777777777777")
_OTHER_ORG = "99999999-9999-9999-9999-999999999999"


def _role(name: str):
    from llc.models.enums import MembershipRole  # noqa: PLC0415

    return MembershipRole(name)


#: Sentinel default: the caller is an admin of their company, as the
#: same-tenant success cases below assume.
_ADMIN = "admin"


def _make_row(secret_name: str = "db_password", version: int = 1) -> MagicMock:
    row = MagicMock()
    row.name = secret_name
    row.version = version
    return row


def _make_client(
    caller_org_id: str,
    is_platform_admin: bool = False,
    membership=_ADMIN,
) -> TestClient:
    from api.user_management.dependencies import get_current_user, require_org_context  # noqa: PLC0415
    from llc.api.secrets import router as secrets_router  # noqa: PLC0415
    from llc.deps import get_session  # noqa: PLC0415

    app = FastAPI()
    app.include_router(secrets_router, prefix="/api/llc")

    mock_session = AsyncMock()
    mock_session.commit = AsyncMock()
    execute_result = MagicMock()
    execute_result.scalar_one.return_value = _make_row()
    # The membership row require_company_admin reads (None = not a member).
    execute_result.scalar_one_or_none.return_value = _role(membership) if membership else None
    mock_session.execute = AsyncMock(return_value=execute_result)

    async def _fake_session():
        yield mock_session

    app.dependency_overrides[get_session] = _fake_session
    app.dependency_overrides[get_current_user] = lambda: {"id": str(_FIXED_USER_ID)}
    app.dependency_overrides[require_org_context] = lambda: TenantContext(
        org_id=uuid.UUID(caller_org_id), user_id=_FIXED_USER_ID, is_platform_admin=is_platform_admin
    )

    set_result = MagicMock()
    set_result.name = "api_key"
    set_result.version = 1
    set_result.company_id = caller_org_id

    patch("llc.api.secrets.SecretService.list", new=AsyncMock(return_value=[])).start()
    patch("llc.api.secrets.SecretService.set", new=AsyncMock(return_value=set_result)).start()
    patch("llc.api.secrets.SecretService.get", new=AsyncMock(return_value="plaintext-value")).start()
    patch("llc.api.secrets.SecretService.revoke", new=AsyncMock(return_value=None)).start()

    return TestClient(app)


@pytest.fixture(autouse=True)
def _master_key(monkeypatch):
    """A disposable master key: the service guard (#23110) refuses with 503 without one, before authorisation runs."""
    monkeypatch.setenv("LLC_SECRET_MASTER_KEY", "disposable-key-for-the-idor-tests")


@pytest.fixture(autouse=True)
def _stop_patches():
    yield
    patch.stopall()


class TestSecretsNoAuth:
    """No credentials at all -> 401 (real get_current_user, not overridden)."""

    def _make_unauthenticated_client(self) -> TestClient:
        from llc.api.secrets import router as secrets_router
        from llc.deps import get_session

        app = FastAPI()
        app.include_router(secrets_router, prefix="/api/llc")

        async def _fake_session():
            yield AsyncMock()

        app.dependency_overrides[get_session] = _fake_session
        return TestClient(app)

    def test_list_secrets_no_token_returns_401(self):
        with unauthenticated_canonical_gate():
            client = self._make_unauthenticated_client()
            resp = client.get(f"/api/llc/secrets/{_OTHER_ORG}")
        assert resp.status_code == 401

    def test_list_secrets_spoofed_header_alone_returns_401(self):
        """The old X-Agent-Company-Id header, with no real auth, no longer works (GH#12147)."""
        with unauthenticated_canonical_gate():
            client = self._make_unauthenticated_client()
            resp = client.get(f"/api/llc/secrets/{_OTHER_ORG}", headers={"X-Agent-Company-Id": _OTHER_ORG})
        assert resp.status_code == 401

    def test_get_secret_no_token_returns_401(self):
        with unauthenticated_canonical_gate():
            client = self._make_unauthenticated_client()
            resp = client.get(f"/api/llc/secrets/{_OTHER_ORG}/db_password")
        assert resp.status_code == 401

    def test_set_secret_no_token_returns_401(self):
        with unauthenticated_canonical_gate():
            client = self._make_unauthenticated_client()
            resp = client.post(
                f"/api/llc/secrets/{_OTHER_ORG}",
                json={"name": "k", "value": "v", "actor": "agent-1"},
            )
        assert resp.status_code == 401

    def test_revoke_secret_no_token_returns_401(self):
        with unauthenticated_canonical_gate():
            client = self._make_unauthenticated_client()
            resp = client.delete(f"/api/llc/secrets/{_OTHER_ORG}/db_password", params={"actor": "agent-1"})
        assert resp.status_code == 401


class TestSecretsIdor:
    # --- list ---

    def test_list_secrets_own_company_returns_200(self):
        org = str(uuid.uuid4())
        client = _make_client(org)
        resp = client.get(f"/api/llc/secrets/{org}")
        assert resp.status_code == 200

    def test_list_secrets_cross_tenant_returns_404(self):
        org = str(uuid.uuid4())
        client = _make_client(org)
        resp = client.get(f"/api/llc/secrets/{_OTHER_ORG}")
        assert resp.status_code == 404

    def test_list_secrets_spoofed_header_cross_tenant_still_404(self):
        """Even with the old header set to the target company, real tenant wins (GH#12147)."""
        org = str(uuid.uuid4())
        client = _make_client(org)
        resp = client.get(f"/api/llc/secrets/{_OTHER_ORG}", headers={"X-Agent-Company-Id": _OTHER_ORG})
        assert resp.status_code == 404

    def test_list_secrets_platform_admin_cross_tenant_allowed(self):
        org = str(uuid.uuid4())
        client = _make_client(org, is_platform_admin=True)
        resp = client.get(f"/api/llc/secrets/{_OTHER_ORG}")
        assert resp.status_code == 200

    # --- set ---

    def test_set_secret_own_company_returns_201(self):
        org = str(uuid.uuid4())
        client = _make_client(org)
        resp = client.post(
            f"/api/llc/secrets/{org}",
            json={"name": "api_key", "value": "s3cr3t", "actor": "agent-1"},
        )
        assert resp.status_code == 201

    def test_set_secret_cross_tenant_returns_404(self):
        org = str(uuid.uuid4())
        client = _make_client(org)
        resp = client.post(
            f"/api/llc/secrets/{_OTHER_ORG}",
            json={"name": "api_key", "value": "s3cr3t", "actor": "agent-1"},
        )
        assert resp.status_code == 404

    # --- get value ---

    def test_get_secret_own_company_returns_200(self):
        org = str(uuid.uuid4())
        client = _make_client(org)
        resp = client.get(f"/api/llc/secrets/{org}/db_password")
        assert resp.status_code == 200
        assert resp.json()["value"] == "plaintext-value"

    def test_get_secret_cross_tenant_returns_404(self):
        org = str(uuid.uuid4())
        client = _make_client(org)
        resp = client.get(f"/api/llc/secrets/{_OTHER_ORG}/db_password")
        assert resp.status_code == 404

    # --- revoke ---

    def test_revoke_secret_own_company_returns_204(self):
        org = str(uuid.uuid4())
        client = _make_client(org)
        resp = client.delete(f"/api/llc/secrets/{org}/db_password", params={"actor": "agent-1"})
        assert resp.status_code == 204

    def test_revoke_secret_cross_tenant_returns_404(self):
        org = str(uuid.uuid4())
        client = _make_client(org)
        resp = client.delete(f"/api/llc/secrets/{_OTHER_ORG}/db_password", params={"actor": "agent-1"})
        assert resp.status_code == 404


class TestSecretsNeedCompanyAdmin:
    """A tenant match is not enough: values and mutations need owner/admin."""

    @staticmethod
    def _calls(org: str):
        return {
            "set": lambda c: c.post(f"/api/llc/secrets/{org}", json={"name": "k", "value": "v", "actor": "a"}),
            "get": lambda c: c.get(f"/api/llc/secrets/{org}/db_password"),
            "revoke": lambda c: c.delete(f"/api/llc/secrets/{org}/db_password", params={"actor": "a"}),
        }

    @pytest.mark.parametrize("op", ["set", "get", "revoke"])
    def test_a_plain_member_is_refused(self, op):
        org = str(uuid.uuid4())
        resp = self._calls(org)[op](_make_client(org, membership="member"))
        assert resp.status_code == 403
        assert "plaintext-value" not in resp.text

    @pytest.mark.parametrize("op", ["set", "get", "revoke"])
    def test_a_tenant_user_with_no_membership_is_refused(self, op):
        org = str(uuid.uuid4())
        resp = self._calls(org)[op](_make_client(org, membership=None))
        assert resp.status_code == 403

    @pytest.mark.parametrize("op, expected", [("set", 201), ("get", 200), ("revoke", 204)])
    def test_an_owner_is_allowed(self, op, expected):
        org = str(uuid.uuid4())
        assert self._calls(org)[op](_make_client(org, membership="owner")).status_code == expected

    @pytest.mark.parametrize("op, expected", [("set", 201), ("get", 200), ("revoke", 204)])
    def test_a_platform_admin_keeps_the_documented_exemption(self, op, expected):
        org = str(uuid.uuid4())
        client = _make_client(org, is_platform_admin=True, membership=None)
        assert self._calls(org)[op](client).status_code == expected

    def test_a_plain_member_may_still_list_names(self):
        org = str(uuid.uuid4())
        assert _make_client(org, membership="member").get(f"/api/llc/secrets/{org}").status_code == 200


class TestSecretsActorIsTheAuthenticatedCaller:
    """#20102: the recorded actor is the session user; a client-supplied ``actor`` is ignored."""

    def test_set_and_revoke_ignore_a_forged_or_non_uuid_actor(self):
        from llc.api.secrets import SecretService  # noqa: PLC0415

        org = str(uuid.uuid4())
        client = _make_client(org)
        forged = str(uuid.uuid4())
        for actor in (forged, "not-a-uuid"):
            assert (
                client.post(f"/api/llc/secrets/{org}", json={"name": "k", "value": "v", "actor": actor}).status_code
                == 201
            )
            assert SecretService.set.await_args.kwargs["actor"] == str(_FIXED_USER_ID)
            assert client.delete(f"/api/llc/secrets/{org}/k", params={"actor": actor}).status_code == 204
            assert SecretService.revoke.await_args.kwargs["actor"] == str(_FIXED_USER_ID)

    def test_the_actor_field_is_optional_for_new_clients(self):
        org = str(uuid.uuid4())
        client = _make_client(org)
        assert client.post(f"/api/llc/secrets/{org}", json={"name": "k", "value": "v"}).status_code == 201
        assert client.delete(f"/api/llc/secrets/{org}/k").status_code == 204
