# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
TDD tests for POST /api/auth/logout.

Tests the logout business logic helpers directly (FastAPI decorator machinery
is a MagicMock in this test environment — see conftest; we test the pure
Python helpers and the integration points that are callable).

Covers:
- _build_end_session_url: returns URL from provider config
- _build_end_session_url: returns None when no end_session_endpoint
- _build_end_session_url: appends post_logout_redirect_uri and id_token_hint
- revoke_jti called with sane TTL when token is valid HS256
- SSO link lookup returns None for unlinked users
"""

import sys
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, NonCallableMock, patch

import pytest

# ---------------------------------------------------------------------------
# Path setup
# ---------------------------------------------------------------------------
_BACKEND = Path(__file__).parent.parent.parent
_ROOT = _BACKEND.parent
sys.path.insert(0, str(_BACKEND))
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _real_auth_import import load_real_auth_and_denylist  # noqa: E402

_SECRET_KEY = "test-logout-secret-key-32characters"
_EXPIRE_MINUTES = 30

# The real services/auth.py and services/token_denylist.py, loaded under the real fastapi (#16988). Only the
# exec of api/auth.py below needs the stubbed one, so it is a step of this file and no option of the loader.
_auth_mod, _dl_mod = load_real_auth_and_denylist(_SECRET_KEY, _EXPIRE_MINUTES)

# ---------------------------------------------------------------------------
# Module stubs for the exec of api/auth.py
# ---------------------------------------------------------------------------
# #11478/#11794: snapshot sys.modules before the stub-heavy bootstrap.  The
# stubs below MUST win even when the real modules are already imported (in a
# whole-backend sweep an earlier test file legitimately imports the real
# fastapi; exec'ing api/auth.py against real FastAPI decorators + MagicMock
# response models raises FastAPIError at collection time).  Everything is
# rolled back after the bootstrap so nothing leaks into later test files.
#
# #14535: the rollback below MUST be scoped to the modules THIS bootstrap
# manages (_BOOTSTRAP_MANAGED_MODULES), not "every sys.modules key that
# appeared during the bootstrap" — api/auth.py transitively imports real,
# unrelated modules (e.g. autobot_shared.redis_client) as a side effect.
# Deleting those from sys.modules leaves a
# dangling reference: the parent package (autobot_shared) keeps a stale
# `.redis_client` attribute pointing at the now-orphaned module, so a later
# monkeypatch.setattr("autobot_shared.redis_client.X", ...) — which resolves
# via getattr on the package before falling back to import — silently patches
# that orphan instead of the module Python creates fresh on the next
# `from autobot_shared.redis_client import X`, and the patch has no effect.
_PRE_BOOTSTRAP_MODULES = dict(sys.modules)

_STUB_MODULE_NAMES = (
    "models.schemas",
    "user_management",
    "user_management.models",
    "user_management.models.user",
    "user_management.models.sso",
    "user_management.services",
    "user_management.database",
    "services.jwks_verifier",
    "services.database",
    "autobot_shared.proxy_utils",
    "fastapi",
    "fastapi.security",
    "sqlalchemy",
    "sqlalchemy.ext",
    "sqlalchemy.ext.asyncio",
    "sqlalchemy.orm",
    "models",
    "models.database",
    "api.security",
)
# The real modules loaded above, put in place for the exec below — also
# bootstrap-managed, so the rollback still resets them rather than leaving this
# file's private copies cached under their real names for other test files.
_REAL_LOADED_MODULE_NAMES = ("services.token_denylist", "services.auth")
_BOOTSTRAP_MANAGED_MODULES = frozenset(("config", *_STUB_MODULE_NAMES, *_REAL_LOADED_MODULE_NAMES))

_cfg_mod = MagicMock()
_cfg_mod.settings = MagicMock()
_cfg_mod.settings.secret_key = _SECRET_KEY
_cfg_mod.settings.access_token_expire_minutes = _EXPIRE_MINUTES
_cfg_mod.settings.trusted_proxies = []
sys.modules["config"] = _cfg_mod

for _mod_name in _STUB_MODULE_NAMES:
    sys.modules[_mod_name] = MagicMock()

# Ensure real jwt_core is reachable (decode_jwt_no_verify_exp used in logout impl)
from autobot_shared.auth.jwt_core import decode_jwt_or_none  # noqa: E402

sys.modules["services.token_denylist"] = _dl_mod
sys.modules["services.auth"] = _auth_mod

# ---------------------------------------------------------------------------
# Load api/auth.py — router.post is a MagicMock so 'logout' is overwritten.
# We extract the helpers before decoration by loading the raw source
# via exec into a fresh namespace.
# ---------------------------------------------------------------------------
_AUTH_ROUTER_PY = _BACKEND / "api" / "auth.py"
_router_ns: dict = {
    "__name__": "api.auth_under_test",
    "__file__": str(_AUTH_ROUTER_PY),
}
# Inject the real helpers this module needs before exec
_router_ns.update(
    {
        "revoke_jti": _dl_mod.revoke_jti,
        "is_jti_revoked": _dl_mod.is_jti_revoked,
    }
)

# Execute the source so helper functions are defined in _router_ns
_router_src = _AUTH_ROUTER_PY.read_text(encoding="utf-8")
exec(compile(_router_src, str(_AUTH_ROUTER_PY), "exec"), _router_ns)  # nosec B102

_build_end_session_url = _router_ns["_build_end_session_url"]
_get_user_sso_link = _router_ns["_get_user_sso_link"]

# #11478/#11794: restore the pre-bootstrap sys.modules state (see snapshot
# above) for exactly the modules this bootstrap stubbed or privately reloaded
# (see #14535 note above for why the scope is deliberate).  Tests only use
# the module references extracted here (_dl_mod, _auth_mod, _router_ns
# values), so none of the forced stubs may outlive this module's import —
# but real modules pulled in as a transitive side effect are left exactly as
# a normal import would have left them.
# ...EXCEPT a real module first imported during this bootstrap that bound a stub at import time
# (`from fastapi import HTTPException` under the MagicMock `fastapi`): that is not how a normal
# import leaves it. Cached, it served autobot_shared.auth.permission_gate and
# revocation_unavailable with a MagicMock HTTPException to every later file in the process, so
# test_auth_proxy_check's 403 path raised "exceptions must derive from BaseException".
_STUB_POISONED = [
    _k
    for _k, _m in list(sys.modules.items())
    if _k not in _PRE_BOOTSTRAP_MODULES
    and _k not in _BOOTSTRAP_MANAGED_MODULES
    and not isinstance(_m, NonCallableMock)
    and any(isinstance(_v, NonCallableMock) for _v in list(getattr(_m, "__dict__", {}).values()))
]
for _k in _STUB_POISONED:
    del sys.modules[_k]
for _k in list(sys.modules):
    if _k not in _BOOTSTRAP_MANAGED_MODULES:
        continue
    if _k not in _PRE_BOOTSTRAP_MODULES:
        del sys.modules[_k]
    elif sys.modules[_k] is not _PRE_BOOTSTRAP_MODULES[_k]:
        sys.modules[_k] = _PRE_BOOTSTRAP_MODULES[_k]
del _PRE_BOOTSTRAP_MODULES, _STUB_POISONED


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _mint_token(username: str = "testuser") -> str:
    svc = _auth_mod.AuthService()
    return svc.create_access_token(data={"sub": username, "admin": False, "role": "user"})


def _mock_sso_link(end_session: str | None = None, post_logout: str | None = None, id_token: str | None = None):
    provider = MagicMock()
    provider.config = {}
    if end_session:
        provider.config["end_session_endpoint"] = end_session
    if post_logout:
        provider.config["post_logout_redirect_uri"] = post_logout
    link = MagicMock()
    link.provider = provider
    link.sso_metadata = {"id_token": id_token} if id_token else {}
    return link


# ---------------------------------------------------------------------------
# _build_end_session_url tests
# ---------------------------------------------------------------------------


class TestBuildEndSessionUrl:
    def test_returns_url_when_configured(self):
        link = _mock_sso_link(end_session="https://idp.example.com/logout")
        result = _build_end_session_url(link)
        assert result == "https://idp.example.com/logout"

    def test_returns_none_when_no_endpoint(self):
        link = _mock_sso_link()
        assert _build_end_session_url(link) is None

    def test_returns_none_when_link_is_none(self):
        assert _build_end_session_url(None) is None

    def test_appends_post_logout_redirect_uri(self):
        link = _mock_sso_link(
            end_session="https://idp.example.com/logout",
            post_logout="https://app.example.com/loggedout",
        )
        result = _build_end_session_url(link)
        assert result is not None
        # urlencode percent-encodes the value; check the key is present and value is encoded
        assert "post_logout_redirect_uri=" in result
        assert "app.example.com" in result

    def test_appends_id_token_hint_when_present(self):
        link = _mock_sso_link(
            end_session="https://idp.example.com/logout",
            id_token="eyJhbGciOiJSUzI1NiJ9.test",
        )
        result = _build_end_session_url(link)
        assert result is not None
        assert "id_token_hint=eyJhbGciOiJSUzI1NiJ9.test" in result

    def test_separator_is_ampersand_when_question_already_present(self):
        link = _mock_sso_link(
            end_session="https://idp.example.com/logout?client_id=abc",
            post_logout="https://app.example.com/done",
        )
        result = _build_end_session_url(link)
        assert result is not None
        assert "&post_logout_redirect_uri=" in result

    def test_post_logout_uri_with_special_chars_is_percent_encoded(self):
        """A post_logout_redirect_uri containing '&' and '=' must be percent-encoded."""
        link = _mock_sso_link(
            end_session="https://idp.example.com/logout",
            post_logout="https://app.example.com/done?foo=bar&baz=qux",
        )
        result = _build_end_session_url(link)
        assert result is not None
        # Raw '&' and '=' from the redirect URI must NOT appear unencoded in params
        assert "post_logout_redirect_uri=https%3A" in result
        assert "foo%3D" in result or "%26" in result


# ---------------------------------------------------------------------------
# _get_user_sso_link test (async DB mock)
# ---------------------------------------------------------------------------


class TestGetUserSsoLink:
    @pytest.fixture(autouse=True)
    def account(self, monkeypatch):
        """The one account lookup every SLM session goes through (#22504)."""
        lookup = AsyncMock(return_value=MagicMock())
        monkeypatch.setattr(_router_ns["auth_service"], "get_user_by_username", lookup)
        return lookup

    @pytest.mark.asyncio
    async def test_an_account_the_lookup_refuses_has_no_link_and_is_not_queried(self, account):
        account.return_value = None
        mock_db = MagicMock(execute=AsyncMock())
        assert await _get_user_sso_link(mock_db, "ambiguous") is None
        account.assert_awaited_once_with(mock_db, "ambiguous")
        mock_db.execute.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_returns_none_when_no_link(self):
        mock_db = MagicMock()
        mock_row = MagicMock()
        mock_row.scalar_one_or_none = MagicMock(return_value=None)
        mock_db.execute = AsyncMock(return_value=mock_row)

        result = await _get_user_sso_link(mock_db, "nolink_user")
        assert result is None

    @pytest.mark.asyncio
    async def test_returns_link_when_found(self):
        fake_link = MagicMock()
        mock_db = MagicMock()
        mock_row = MagicMock()
        mock_row.scalar_one_or_none = MagicMock(return_value=fake_link)
        mock_db.execute = AsyncMock(return_value=mock_row)

        result = await _get_user_sso_link(mock_db, "linked_user")
        assert result is fake_link


# ---------------------------------------------------------------------------
# revoke_jti integration: TTL derived from token exp
# ---------------------------------------------------------------------------


class TestRevokeTtlFromToken:
    @pytest.mark.asyncio
    async def test_revoke_called_with_positive_ttl(self):
        """revoke_jti must be called with ttl_seconds >= 1 for a fresh token."""
        token = _mint_token("alice")
        claims = decode_jwt_or_none(token, secret=_SECRET_KEY)
        assert claims is not None
        jti = claims["jti"]
        exp = int(claims["exp"])
        expected_ttl = max(1, exp - int(time.time()))

        # #18663: the denylist is the SLM's own PostgreSQL now; spy on the store
        # write (its SQL is tested in tests/services/test_auth_revocation_store_18663.py).
        store_write = AsyncMock(return_value=None)
        with patch.object(_dl_mod, "_revoke", store_write):
            await _dl_mod.revoke_jti(jti, ttl_seconds=expected_ttl)

        store_write.assert_awaited_once()
        written_jti, written_ttl = store_write.call_args.args
        assert written_jti == jti and written_ttl >= 1
