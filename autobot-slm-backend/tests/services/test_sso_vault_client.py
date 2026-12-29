# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Unit tests for SSO unified-vault client and rotation service (#10153, #10154).

The conftest pre-stubs user_management.services.*, so the modules are loaded by path (as test_sso_service.py does).
"""

from __future__ import annotations

import base64
import os
import sys
import types
import uuid
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from autobot_shared.testkit.module_loader import load_module_from_path
from autobot_shared.time_utils import utc_timestamp

# Directory of the autobot-slm-backend package root
_BACKEND = Path(__file__).parent.parent.parent
import test_slm_vault_double as _slm_double  # noqa: E402  (#22630: the SLM vault over in-memory rows)

_TYPE_SSO = "sso-credential"


# Pre-stub aiohttp (not installed in test env) before loading vault client
if "aiohttp" not in sys.modules:
    sys.modules["aiohttp"] = MagicMock()
    sys.modules["aiohttp.ClientTimeout"] = MagicMock()
    sys.modules["aiohttp.ClientSession"] = MagicMock()

# Pre-stub autobot_shared.http_client with the real sign_request signature; get_http_client is a placeholder
# (#13134) that individual tests replace via patch.object(_vault_client_mod, "get_http_client", ...).
_hs_mod = types.ModuleType("autobot_shared.http_client")


def _sign_stub(service_id, service_key, method, path, timestamp):
    return {
        "X-Service-ID": service_id,
        "X-Service-Signature": "fakesig",
        "X-Service-Timestamp": str(timestamp),
    }


_hs_mod.sign_request = _sign_stub  # type: ignore[attr-defined]
_hs_mod.get_http_client = MagicMock()  # type: ignore[attr-defined]
sys.modules["autobot_shared.http_client"] = _hs_mod
if "autobot_shared" not in sys.modules:
    sys.modules["autobot_shared"] = types.ModuleType("autobot_shared")

# Pre-stub user_management.models.sso so sso_rotation lazy imports succeed
_sso_model_stub = MagicMock()
sys.modules.setdefault("user_management.models.sso", _sso_model_stub)

# Pre-stub user_management.services.vault_client (lazy-imported in rotation); tests replace its AsyncMocks.
_uvc_stub = types.ModuleType("user_management.services.vault_client")
_uvc_stub.vault_rewrap_kek = AsyncMock()  # type: ignore[attr-defined]
_uvc_stub.vault_rotate = AsyncMock()  # type: ignore[attr-defined]
_uvc_stub.vault_read = AsyncMock()  # type: ignore[attr-defined]
_uvc_stub.vault_delete = AsyncMock()  # type: ignore[attr-defined]
_uvc_stub.vault_list = AsyncMock()  # type: ignore[attr-defined]
_uvc_stub.vault_create = AsyncMock()  # type: ignore[attr-defined]
# a distinct class: an `except` on it must not catch every error
_uvc_stub.VaultClientError = type("VaultClientError", (Exception,), {})  # type: ignore[attr-defined]
_uvc_stub.VaultSecretNotFound = Exception  # type: ignore[attr-defined]
_uvc_stub.is_configured = lambda: False  # type: ignore[attr-defined]
sys.modules["user_management.services.vault_client"] = _uvc_stub

# Load vault_client directly (reads real module code)
_vault_client_mod = load_module_from_path(
    "_vault_client_under_test", _BACKEND / "user_management/services/vault_client.py", register=False
)


def _load_rotation():
    """Load sso_rotation by path under the double's import seams (attribute patches only)."""
    with _slm_double.import_seams():
        return load_module_from_path(
            "_sso_rotation_under_test", _BACKEND / "user_management/services/sso_rotation.py", register=False
        )


# Load sso_rotation directly (needs minimal stubs)
_sso_rotation_mod = _load_rotation()


def _install_vault(monkeypatch):
    """The in-memory SLM vault, bound as the ``slm_vault`` the loaded sso_rotation module uses."""
    return _slm_double.install(monkeypatch, _sso_rotation_mod)


# Helpers


def _mock_session():
    session = AsyncMock()
    result_mock = MagicMock()
    result_mock.scalar_one_or_none.return_value = None
    session.execute.return_value = result_mock
    return session


def _mock_provider(provider_id: uuid.UUID, config: dict) -> MagicMock:
    p = MagicMock()
    p.id = provider_id
    p.config = config
    return p


def _fake_http_client(resp_mock: AsyncMock) -> MagicMock:
    """Build a get_http_client() stand-in whose tracked_request() yields resp_mock.

    Mirrors HTTPClientManager.tracked_request()'s async-context-manager shape
    (#13134: vault_client._request() no longer opens its own ClientSession).
    """
    tracked_cm = AsyncMock()
    tracked_cm.__aenter__ = AsyncMock(return_value=resp_mock)
    tracked_cm.__aexit__ = AsyncMock(return_value=False)

    client_mock = MagicMock()
    client_mock.tracked_request = MagicMock(return_value=tracked_cm)
    return client_mock


# vault_client tests


class TestUnifiedVaultClientConfig:
    # --- legacy HMAC path ---

    def test_check_configured_raises_when_both_keys_missing(self, monkeypatch):
        monkeypatch.setattr(_vault_client_mod, "_SERVICE_KEY", "")
        monkeypatch.setenv("AUTOBOT_INTERNAL_API_KEY", "")
        with pytest.raises(_vault_client_mod.VaultClientError, match="AUTOBOT_INTERNAL_API_KEY"):
            _vault_client_mod._check_configured()

    def test_check_configured_passes_with_service_key(self, monkeypatch):
        monkeypatch.setattr(_vault_client_mod, "_SERVICE_KEY", "aabbcc" * 10)
        monkeypatch.setenv("AUTOBOT_INTERNAL_API_KEY", "")
        _vault_client_mod._check_configured()  # must not raise

    def test_is_configured_false_without_either_key(self, monkeypatch):
        monkeypatch.setattr(_vault_client_mod, "_SERVICE_KEY", "")
        monkeypatch.setenv("AUTOBOT_INTERNAL_API_KEY", "")
        assert _vault_client_mod.is_configured() is False

    def test_is_configured_true_with_service_key(self, monkeypatch):
        monkeypatch.setattr(_vault_client_mod, "_SERVICE_KEY", "aabbcc" * 10)
        monkeypatch.setenv("AUTOBOT_INTERNAL_API_KEY", "")
        assert _vault_client_mod.is_configured() is True

    def test_auth_headers_returns_hmac_three_keys_when_no_internal_key(self, monkeypatch):
        monkeypatch.setenv("AUTOBOT_INTERNAL_API_KEY", "")
        monkeypatch.setattr(_vault_client_mod, "_SERVICE_KEY", "aabbcc" * 10)
        monkeypatch.setattr(_vault_client_mod, "_SERVICE_ID", "test-slm")
        headers = _vault_client_mod._auth_headers("POST", "/api/v2/secrets/system")
        assert set(headers.keys()) == {"X-Service-ID", "X-Service-Signature", "X-Service-Timestamp"}
        assert headers["X-Service-ID"] == "test-slm"

    # --- Option A: X-Internal-API-Key path (#10492) ---

    def test_is_configured_true_with_internal_api_key(self, monkeypatch):
        monkeypatch.setattr(_vault_client_mod, "_SERVICE_KEY", "")
        monkeypatch.setenv("AUTOBOT_INTERNAL_API_KEY", "shared-secret-key")
        assert _vault_client_mod.is_configured() is True

    def test_check_configured_passes_with_internal_api_key(self, monkeypatch):
        monkeypatch.setattr(_vault_client_mod, "_SERVICE_KEY", "")
        monkeypatch.setenv("AUTOBOT_INTERNAL_API_KEY", "shared-secret-key")
        _vault_client_mod._check_configured()  # must not raise

    def test_auth_headers_prefers_internal_api_key_over_hmac(self, monkeypatch):
        """When AUTOBOT_INTERNAL_API_KEY is set it wins over SLM_SERVICE_KEY (Option A)."""
        monkeypatch.setenv("AUTOBOT_INTERNAL_API_KEY", "my-shared-key")
        monkeypatch.setattr(_vault_client_mod, "_SERVICE_KEY", "aabbcc" * 10)
        headers = _vault_client_mod._auth_headers("GET", "/api/v2/secrets/system")
        assert set(headers.keys()) == {"X-Internal-API-Key"}
        assert headers["X-Internal-API-Key"] == "my-shared-key"

    def test_auth_headers_only_internal_key_no_hmac_fields(self, monkeypatch):
        monkeypatch.setenv("AUTOBOT_INTERNAL_API_KEY", "only-this-key")
        monkeypatch.setattr(_vault_client_mod, "_SERVICE_KEY", "")
        headers = _vault_client_mod._auth_headers("POST", "/api/v2/secrets/system")
        assert "X-Service-Signature" not in headers
        assert headers.get("X-Internal-API-Key") == "only-this-key"

    @pytest.mark.asyncio
    async def test_request_raises_secret_not_found_on_404(self, monkeypatch):
        monkeypatch.setattr(_vault_client_mod, "_SERVICE_KEY", "aabbcc" * 10)

        # Simulate a 404 response via the pooled client's tracked_request() (#13134)
        resp_mock = AsyncMock()
        resp_mock.status = 404
        resp_mock.ok = False

        with patch.object(_vault_client_mod, "get_http_client", return_value=_fake_http_client(resp_mock)):
            with pytest.raises(_vault_client_mod.VaultSecretNotFound):
                await _vault_client_mod._request("GET", "/api/v2/secrets/system/some-id")

    @pytest.mark.asyncio
    async def test_request_raises_client_error_on_500(self, monkeypatch):
        monkeypatch.setattr(_vault_client_mod, "_SERVICE_KEY", "aabbcc" * 10)

        resp_mock = AsyncMock()
        resp_mock.status = 500
        resp_mock.ok = False
        resp_mock.text = AsyncMock(return_value="internal error")

        with patch.object(_vault_client_mod, "get_http_client", return_value=_fake_http_client(resp_mock)):
            with pytest.raises(_vault_client_mod.VaultClientError):
                await _vault_client_mod._request("GET", "/api/v2/secrets/system/some-id")

    @pytest.mark.asyncio
    async def test_rewrap_targets_service_system_path(self, monkeypatch):
        """vault_rewrap_kek must hit the service-auth /system/{id}/rewrap route,
        not the user-auth /{id}/rewrap route (which would 401 under service HMAC)."""
        captured = {}

        async def _fake_request(method, path, **kwargs):
            captured["method"] = method
            captured["path"] = path
            return {"id": "x", "version": 1}

        monkeypatch.setattr(_vault_client_mod, "_request", _fake_request)
        sid = uuid.uuid4()
        await _vault_client_mod.vault_rewrap_kek(sid, "Zm9vYmFy")
        assert captured["method"] == "POST"
        assert captured["path"] == f"/api/v2/secrets/system/{sid}/rewrap"


# sso_rotation tests — staleness


class TestSSORotationStaleness:
    def test_none_timestamp_is_stale(self):
        assert _sso_rotation_mod._is_stale(None) is True

    def test_recent_timestamp_not_stale(self):
        max_age = _sso_rotation_mod.SSO_SECRET_MAX_AGE_DAYS
        fresh = (datetime.now(timezone.utc) - timedelta(days=max_age - 1)).isoformat()
        assert _sso_rotation_mod._is_stale(fresh) is False

    def test_old_timestamp_is_stale(self):
        max_age = _sso_rotation_mod.SSO_SECRET_MAX_AGE_DAYS
        old = (datetime.now(timezone.utc) - timedelta(days=max_age + 1)).isoformat()
        assert _sso_rotation_mod._is_stale(old) is True

    def test_invalid_timestamp_is_stale(self):
        assert _sso_rotation_mod._is_stale("not-a-date") is True

    def test_check_staleness_returns_per_field_report(self):
        pid = uuid.uuid4()
        max_age = _sso_rotation_mod.SSO_SECRET_MAX_AGE_DAYS
        old = (datetime.now(timezone.utc) - timedelta(days=max_age + 5)).isoformat()
        config = {"client_secret_rotated_at": old}
        report = _sso_rotation_mod.check_staleness(pid, config, fields=["client_secret"])
        assert report["client_secret"]["stale"] is True
        assert report["client_secret"]["max_age_days"] == max_age

    def test_check_staleness_fresh_not_stale(self):
        pid = uuid.uuid4()
        fresh = utc_timestamp()
        config = {"client_secret_rotated_at": fresh}
        report = _sso_rotation_mod.check_staleness(pid, config, fields=["client_secret"])
        assert report["client_secret"]["stale"] is False

    def test_check_staleness_unknown_timestamp_is_stale(self):
        pid = uuid.uuid4()
        report = _sso_rotation_mod.check_staleness(pid, {}, fields=["client_secret"])
        assert report["client_secret"]["stale"] is True


# sso_rotation — rotate_kek


def _make_session_with_provider(provider):
    """Return an AsyncMock session whose execute().scalar_one_or_none() yields *provider*."""
    session = _mock_session()
    result_mock = MagicMock()
    result_mock.scalar_one_or_none.return_value = provider
    session.execute.return_value = result_mock
    return session


# A valid new root key (url-safe base64 of 32 bytes): the SLM vault derives its KEK from it before any lookup.
_NEW_ROOT_KEY = base64.urlsafe_b64encode(b"k" * 32).decode()


class TestRotateKEK:
    @pytest.mark.asyncio
    async def test_rotate_kek_calls_vault_rewrap_and_returns_result(self, monkeypatch):
        _install_vault(monkeypatch)
        pid = uuid.uuid4()
        vault_id = uuid.uuid4()

        provider = _mock_provider(pid, {"client_secret_vault_id": str(vault_id)})
        # the model the module queries is a mock here
        monkeypatch.setattr(_sso_rotation_mod, "SSOProvider", MagicMock())
        session = _make_session_with_provider(provider)

        rewrap_ret = {"id": str(vault_id), "version": 2, "name": "test"}
        _uvc_stub.vault_rewrap_kek = AsyncMock(return_value=rewrap_ret)

        with _rotation_stubs():
            result = await _sso_rotation_mod.rotate_kek(
                session,
                provider_id=pid,
                field="client_secret",
                new_root_key_b64=_NEW_ROOT_KEY,
                actor_id="admin",
            )

        assert result["action"] == "rotate_kek"
        assert result["vault_id"] == str(vault_id)
        assert "rotated_at" in result

    @pytest.mark.asyncio
    async def test_rotate_kek_raises_when_no_vault_id_in_config(self, monkeypatch):
        _install_vault(monkeypatch)
        pid = uuid.uuid4()
        provider = _mock_provider(pid, {})  # no vault_id
        monkeypatch.setattr(_sso_rotation_mod, "SSOProvider", MagicMock())
        session = _make_session_with_provider(provider)

        with _rotation_stubs(), pytest.raises(_sso_rotation_mod.SSORotationError, match="vault_id"):
            await _sso_rotation_mod.rotate_kek(
                session, provider_id=pid, field="client_secret", new_root_key_b64=_NEW_ROOT_KEY
            )

    @pytest.mark.asyncio
    async def test_rotate_kek_raises_when_the_stored_vault_id_is_malformed(self, monkeypatch):
        _install_vault(monkeypatch)
        pid = uuid.uuid4()
        provider = _mock_provider(pid, {"client_secret_vault_id": "not-a-uuid"})
        monkeypatch.setattr(_sso_rotation_mod, "SSOProvider", MagicMock())
        session = _make_session_with_provider(provider)
        _uvc_stub.vault_rewrap_kek = AsyncMock()

        with _rotation_stubs(), pytest.raises(_sso_rotation_mod.SSORotationError, match="usable vault_id"):
            await _sso_rotation_mod.rotate_kek(
                session, provider_id=pid, field="client_secret", new_root_key_b64=_NEW_ROOT_KEY
            )
        _uvc_stub.vault_rewrap_kek.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_rotate_kek_raises_when_provider_not_found(self, monkeypatch):
        _install_vault(monkeypatch)
        monkeypatch.setattr(_sso_rotation_mod, "SSOProvider", MagicMock())
        session = _make_session_with_provider(None)

        with _rotation_stubs(), pytest.raises(_sso_rotation_mod.SSORotationError, match="not found"):
            await _sso_rotation_mod.rotate_kek(
                session, provider_id=uuid.uuid4(), field="client_secret", new_root_key_b64=_NEW_ROOT_KEY
            )

    @pytest.mark.asyncio
    async def test_rotate_kek_raises_when_the_entry_vanishes_after_the_rewrap(self, monkeypatch):
        slm = _install_vault(monkeypatch)
        pid = uuid.uuid4()
        monkeypatch.setattr(slm.rotation, "rewrap_secret", AsyncMock(return_value=True))
        monkeypatch.setattr(slm.module, "get_entry", AsyncMock(return_value=None))
        session = _make_session_with_provider(_mock_provider(pid, {}))

        with _rotation_stubs(), pytest.raises(_sso_rotation_mod.SSORotationError, match="vanished"):
            await _sso_rotation_mod.rotate_kek(
                session, provider_id=pid, field="client_secret", new_root_key_b64=_NEW_ROOT_KEY
            )

    @pytest.mark.asyncio
    async def test_a_vault_response_does_not_reach_the_rotation_error(self, monkeypatch):  # #21900
        _install_vault(monkeypatch)
        quoting = AsyncMock(side_effect=_uvc_stub.VaultClientError("HTTP 500: the response body"))
        monkeypatch.setattr(_sso_rotation_mod, "_backend_vault_id", quoting)
        rotation = {"provider_id": uuid.uuid4(), "field": "client_secret", "new_root_key_b64": _NEW_ROOT_KEY}
        with pytest.raises(_sso_rotation_mod.SSORotationError, match=": VaultClientError$"):
            await _sso_rotation_mod.rotate_kek(None, **rotation)

    @pytest.mark.asyncio
    async def test_rotate_kek_rewraps_an_slm_vault_entry_without_a_vault_id(self, monkeypatch):
        """#22630: a field saved after the SLM vault holds no ``_vault_id``; its DEK is re-wrapped in the SLM vault."""
        slm = _install_vault(monkeypatch)
        pid = uuid.uuid4()
        name = f"sso:provider:{pid}:client_secret"
        await slm.module.set_secret(None, name, "kept-secret", secret_type=_TYPE_SSO, actor="admin")
        before = dict(slm.rows[name].wrapped_dek)
        new_root = base64.urlsafe_b64encode(os.urandom(32)).decode()
        _uvc_stub.vault_rewrap_kek = AsyncMock()
        session = _make_session_with_provider(_mock_provider(pid, {}))

        with _rotation_stubs():
            result = await _sso_rotation_mod.rotate_kek(
                session, provider_id=pid, field="client_secret", new_root_key_b64=new_root, actor_id="admin-2"
            )

        assert result["action"] == "rotate_kek" and result["vault_name"] == name
        assert result["vault_id"] == str(slm.rows[name].secret_id)  # the route answers with it
        _uvc_stub.vault_rewrap_kek.assert_not_awaited()
        assert slm.rows[name].wrapped_dek != before
        assert [(e["actor"], e["operation"]) for e in slm.audit] == [("admin", "set"), ("admin-2", "rewrap")]
        monkeypatch.setenv("AUTOBOT_SECRETS_ROOT_KEY", new_root)  # the operator then switches the key
        assert await slm.module.get_secret(None, name) == "kept-secret"
        assert new_root not in repr(slm.audit)

    @pytest.mark.asyncio
    async def test_a_rotate_retried_after_the_rewrap_landed_succeeds(self, monkeypatch):
        """The rewrap commits before the provider timestamp; a failure there must not strand the retry."""
        slm = _install_vault(monkeypatch)
        pid = uuid.uuid4()
        name = f"sso:provider:{pid}:client_secret"
        await slm.module.set_secret(None, name, "kept-secret", secret_type=_TYPE_SSO, actor="admin")
        new_root = base64.urlsafe_b64encode(os.urandom(32)).decode()
        session = _make_session_with_provider(_mock_provider(pid, {}))
        finish = _sso_rotation_mod._finish_rewrap
        monkeypatch.setattr(_sso_rotation_mod, "_finish_rewrap", AsyncMock(side_effect=RuntimeError("db down")))
        with _rotation_stubs(), pytest.raises(RuntimeError):
            await _sso_rotation_mod.rotate_kek(
                session, provider_id=pid, field="client_secret", new_root_key_b64=new_root, actor_id="admin-2"
            )
        monkeypatch.setattr(_sso_rotation_mod, "_finish_rewrap", finish)

        with _rotation_stubs():
            result = await _sso_rotation_mod.rotate_kek(
                session, provider_id=pid, field="client_secret", new_root_key_b64=new_root, actor_id="admin-2"
            )

        assert result["action"] == "rotate_kek" and result["vault_name"] == name
        assert [e["operation"] for e in slm.audit] == ["set", "rewrap"]  # the retry added no second rewrap
        assert new_root not in repr(slm.audit)


# sso_rotation — rotate_value


def _rotation_stubs():
    """The provider-config write and the rotation audit row, stubbed for a value rotation."""
    stack = ExitStack()
    stack.update = stack.enter_context(patch.object(_sso_rotation_mod, "_update_provider_config", new=AsyncMock()))
    stack.enter_context(patch.object(_sso_rotation_mod, "_write_audit", new=AsyncMock()))
    return stack


class TestRotateValue:
    """#22630: a value rotation re-seals the entry in the SLM's own vault, addressed by its canonical name."""

    @pytest.mark.asyncio
    async def test_rotate_value_stages_the_value_pending_and_the_old_one_stays_active(self, monkeypatch):
        """#23201: until the provider commit, the vault still serves the previous credential."""
        slm = _install_vault(monkeypatch)
        pid = uuid.uuid4()
        name = f"sso:provider:{pid}:client_secret"
        await slm.module.set_secret(
            None, name, "old-secret", secret_type=_TYPE_SSO, actor="admin"
        )  # pragma: allowlist secret
        monkeypatch.setattr(_sso_rotation_mod, "SSOProvider", MagicMock())
        session = _make_session_with_provider(provider := _mock_provider(pid, {}))

        with _rotation_stubs() as stubs:
            result = await _sso_rotation_mod.rotate_value(
                session, provider_id=pid, field="client_secret", new_value="new-super-secret", actor_id="admin-2"
            )
            record = _sso_rotation_mod.record_promoted_rotation
            assert not await record(session, pid, "client_secret", result["rotated_at"])  # nothing staged: obsolete
            provider.config["client_secret_rotation_staged_at"] = result["rotated_at"]  # what the staging write set
            assert await record(session, pid, "client_secret", result["rotated_at"])

        staged, stamped = (c.args[2] for c in stubs.update.await_args_list)  # the obsolete call wrote nothing (#23223)
        assert list(staged) == ["client_secret_rotation_staged_at"] and "client_secret_rotated_at" in stamped
        assert result["action"] == "rotate_value" and result["operation"] == "pending"
        assert await slm.module.get_secret(None, name) == "old-secret"
        staged_row = await slm.module._find(None, slm.module.pending_name(name))
        assert slm.module._open(staged_row) == "new-super-secret"  # staged names are not addressable by get_secret

    @pytest.mark.asyncio
    async def test_a_locked_provider_load_refreshes_a_stale_cached_row(self, monkeypatch):
        """``expire_on_commit=False`` keeps a cached ``config``: FOR UPDATE alone would not refresh it (#23223)."""
        query = MagicMock()
        query.where.return_value = query.with_for_update.return_value = query.execution_options.return_value = query
        monkeypatch.setattr(_sso_rotation_mod, "select", lambda *_: query)  # the stub's select is an inert mock chain
        session, pid = _make_session_with_provider(_mock_provider(uuid.uuid4(), {})), uuid.uuid4()
        await _sso_rotation_mod._load_provider(session, pid, lock=True)
        query.with_for_update.assert_called_once_with()
        query.execution_options.assert_called_once_with(populate_existing=True)
        query.reset_mock()
        await _sso_rotation_mod._load_provider(session, pid)
        assert not (query.with_for_update.called or query.execution_options.called)

    @pytest.mark.asyncio
    async def test_a_failed_provider_save_leaves_current_unchanged_and_nothing_rotated(self, monkeypatch):
        slm = _install_vault(monkeypatch)
        pid = uuid.uuid4()
        name = f"sso:provider:{pid}:client_secret"
        await slm.module.set_secret(None, name, "old-secret", secret_type=_TYPE_SSO, actor="admin")
        monkeypatch.setattr(_sso_rotation_mod, "SSOProvider", MagicMock())
        session = _make_session_with_provider(_mock_provider(pid, {}))
        audit = AsyncMock()

        with patch.object(_sso_rotation_mod, "_update_provider_config", new=AsyncMock(side_effect=RuntimeError("db"))):
            with patch.object(_sso_rotation_mod, "_write_audit", new=audit), pytest.raises(RuntimeError):
                await _sso_rotation_mod.rotate_value(
                    session, provider_id=pid, field="client_secret", new_value="new-super-secret"
                )

        audit.assert_not_awaited()  # no rotate_value row, and the route promotes only after a successful commit
        assert await slm.module.get_secret(None, name) == "old-secret"

    @pytest.mark.asyncio
    async def test_a_value_rotation_during_a_root_key_rotation_is_unavailable_not_a_bad_request(self, monkeypatch):
        """#23198: the refusal is ``SSORotationUnavailable`` (a 503 at the route), never a 400."""
        slm = _install_vault(monkeypatch)
        pid = uuid.uuid4()
        name = f"sso:provider:{pid}:client_secret"
        await slm.module.set_secret(None, name, "old-secret", secret_type=_TYPE_SSO, actor="admin")
        await slm.rotation.rewrap_secret(None, name, _NEW_ROOT_KEY)
        monkeypatch.setattr(_sso_rotation_mod, "SSOProvider", MagicMock())
        session = _make_session_with_provider(_mock_provider(pid, {}))

        with _rotation_stubs(), pytest.raises(_sso_rotation_mod.SSORotationUnavailable) as refused:
            await _sso_rotation_mod.rotate_value(session, provider_id=pid, field="client_secret", new_value="new")

        assert str(refused.value) == slm.module.ROTATION_IN_PROGRESS_DETAIL
        monkeypatch.setenv("AUTOBOT_SECRETS_ROOT_KEY", _NEW_ROOT_KEY)  # the entry now opens only under the new root
        assert await slm.module.get_secret(None, name) == "old-secret"

    @pytest.mark.asyncio
    async def test_promote_rotation_makes_the_pending_value_current_and_is_idempotent(self, monkeypatch):
        slm = _install_vault(monkeypatch)
        pid = uuid.uuid4()
        name = f"sso:provider:{pid}:client_secret"
        await slm.module.set_secret(None, name, "old-secret", secret_type=_TYPE_SSO, actor="admin")
        monkeypatch.setattr(_sso_rotation_mod, "SSOProvider", MagicMock())
        session = _make_session_with_provider(_mock_provider(pid, {}))
        with _rotation_stubs():
            await _sso_rotation_mod.rotate_value(
                session, provider_id=pid, field="client_secret", new_value="new-super-secret", actor_id="admin-2"
            )

        vault_id = await _sso_rotation_mod.promote_rotation(provider_id=pid, field="client_secret", actor_id="admin-2")

        assert vault_id == slm.rows[name].secret_id
        assert await slm.module.get_secret(None, name) == "new-super-secret"
        assert slm.names() == [name]
        assert await _sso_rotation_mod.promote_rotation(provider_id=pid, field="client_secret") == vault_id  # a retry
        assert "new-super-secret" not in repr(slm.audit)

    @pytest.mark.asyncio
    async def test_rotate_value_raises_when_provider_not_found(self, monkeypatch):
        _install_vault(monkeypatch)
        monkeypatch.setattr(_sso_rotation_mod, "SSOProvider", MagicMock())
        session = _make_session_with_provider(None)

        with pytest.raises(_sso_rotation_mod.SSORotationError, match="not found"):
            await _sso_rotation_mod.rotate_value(
                session, provider_id=uuid.uuid4(), field="client_secret", new_value="x"
            )

    @pytest.mark.asyncio
    async def test_rotate_value_refuses_an_unknown_field_before_any_vault_write(self, monkeypatch):
        """``client_secert`` names no provider secret: no entry may be created and no rotation reported."""
        slm = _install_vault(monkeypatch)
        monkeypatch.setattr(_sso_rotation_mod, "SSOProvider", MagicMock())
        session = _make_session_with_provider(_mock_provider(uuid.uuid4(), {}))

        with pytest.raises(_sso_rotation_mod.SSORotationError, match="not an SSO secret field"):
            await _sso_rotation_mod.rotate_value(
                session, provider_id=uuid.uuid4(), field="client_secert", new_value="x"
            )

        assert slm.names() == [] and slm.audit == []


# Module-level constant env override (SSO_SECRET_MAX_AGE_DAYS)


class TestMaxAgeDaysConstant:
    def test_default_is_90(self):
        # Default when env var not set is 90
        assert _sso_rotation_mod._DEFAULT_MAX_AGE_DAYS == 90

    def test_resolver_returns_default_for_invalid_value(self, monkeypatch):
        monkeypatch.setenv("SSO_SECRET_MAX_AGE_DAYS", "bad-value")
        result = _sso_rotation_mod._resolve_max_age_days()
        assert result == 90

    def test_resolver_returns_default_for_zero(self, monkeypatch):
        monkeypatch.setenv("SSO_SECRET_MAX_AGE_DAYS", "0")
        result = _sso_rotation_mod._resolve_max_age_days()
        assert result == 90

    def test_resolver_returns_custom_valid_value(self, monkeypatch):
        monkeypatch.setenv("SSO_SECRET_MAX_AGE_DAYS", "30")
        result = _sso_rotation_mod._resolve_max_age_days()
        assert result == 30
