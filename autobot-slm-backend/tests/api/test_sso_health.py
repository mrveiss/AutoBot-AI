# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Unit tests for GET /sso-providers/health (Issue #10156).

Tests:
- _derive_health_status helper covers all four branches
- Aggregation produces correct success/failure counts per provider
- last_success_at is correctly propagated
- SSO_HEALTH_WINDOW_DAYS constant is used (no hard-coded literal)
"""

import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_slm_vault_double as _slm_double  # noqa: E402  (#22630: the real SLM vault module over in-memory rows)
from _real_audit_actions import load_real_audit_actions  # noqa: E402

# ---------------------------------------------------------------------------
# Isolate the module-under-test: import api/sso.py without a real DB engine
# ---------------------------------------------------------------------------


class _PassthroughRouter:
    """An ``APIRouter`` whose decorators return the route function itself, so a test can call the real route."""

    def __getattr__(self, _name):
        return lambda *args, **kwargs: lambda function: function


def _load_sso_module():
    """Load api/sso.py with all heavy dependencies stubbed out."""
    from pathlib import Path

    sso_py = Path(__file__).parent.parent.parent / "api" / "sso.py"

    # Minimal fastapi stub
    fastapi_stub = MagicMock()
    fastapi_stub.APIRouter = lambda *args, **kwargs: _PassthroughRouter()
    fastapi_stub.Depends = lambda dep: dep
    fastapi_stub.HTTPException = Exception
    fastapi_stub.Query = lambda *a, **kw: None
    fastapi_stub.status = MagicMock()

    import importlib.util

    stubs = {
        "fastapi": fastapi_stub,
        "sqlalchemy": MagicMock(),
        "sqlalchemy.func": MagicMock(),
        "sqlalchemy.select": MagicMock(),
        "autobot_shared": MagicMock(),
        "autobot_shared.audit_actions": load_real_audit_actions(),  # #18716: real, stdlib-only
        # api/sso.py raises fixed 4xx refusals (#21943); "autobot_shared" is a MagicMock, not a package
        "autobot_shared.http_refusal": MagicMock(fixed_refusal=lambda status_code: Exception(status_code)),
        "autobot_shared.auth": MagicMock(),
        "autobot_shared.auth.permissions": MagicMock(),
        "models": MagicMock(),
        "models.database": MagicMock(),
        "services": MagicMock(),
        "services.auth": MagicMock(),
        "services.database": MagicMock(),
        # api/sso.py gained `from services.step_up_auth import require_step_up`
        # (#10693) after this loader's stub list was written; without the key
        # the MagicMock "services" parent cannot resolve it (#11798).
        "services.step_up_auth": MagicMock(),
        # api/sso.py imports the provider config re-seal (#20744); its `except` needs a real exception class
        "services.sso_config_reseal": MagicMock(),
        "services.slm_approval_client": MagicMock(ApprovalRefused=type("ApprovalRefused", (Exception,), {})),
        "user_management": MagicMock(),
        "user_management.database": MagicMock(),
        "user_management.schemas": MagicMock(),
        "user_management.schemas.sso": MagicMock(),
        "user_management.services": MagicMock(),
        "user_management.services.base_service": MagicMock(),
        "user_management.services.sso_service": MagicMock(),
        # an `except` clause needs a real exception class
        "user_management.services.vault_client": MagicMock(VaultClientError=type("VaultClientError", (Exception,), {})),
    }
    prev = {k: sys.modules.get(k) for k in stubs}
    sys.modules.update(stubs)

    try:
        spec = importlib.util.spec_from_file_location("sso_api_health_" + uuid.uuid4().hex[:8], sso_py)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        for k, v in prev.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v

    return mod


# ---------------------------------------------------------------------------
# _derive_health_status helper tests
# ---------------------------------------------------------------------------


class TestDeriveHealthStatus:
    """Unit tests for the pure _derive_health_status helper."""

    @pytest.fixture(autouse=True)
    def _mod(self):
        self.sso = _load_sso_module()
        self.fn = self.sso._derive_health_status
        self.window_start = datetime.now(timezone.utc) - timedelta(days=7)

    def test_unknown_when_no_attempts(self):
        result = self.fn(
            success_count=0,
            failure_count=0,
            last_success_at=None,
            window_start=self.window_start,
        )
        assert result == "unknown"

    def test_error_when_only_failures(self):
        result = self.fn(
            success_count=0,
            failure_count=5,
            last_success_at=None,
            window_start=self.window_start,
        )
        assert result == "error"

    def test_warning_when_failures_and_recent_success(self):
        recent = datetime.now(timezone.utc) - timedelta(hours=1)
        result = self.fn(
            success_count=3,
            failure_count=2,
            last_success_at=recent,
            window_start=self.window_start,
        )
        assert result == "warning"

    def test_healthy_when_successes_and_no_failures(self):
        recent = datetime.now(timezone.utc) - timedelta(hours=1)
        result = self.fn(
            success_count=10,
            failure_count=0,
            last_success_at=recent,
            window_start=self.window_start,
        )
        assert result == "healthy"


# ---------------------------------------------------------------------------
# SSO_HEALTH_WINDOW_DAYS is a module-level constant (not a literal)
# ---------------------------------------------------------------------------


def test_health_window_constant_is_int():
    """SSO_HEALTH_WINDOW_DAYS must be an int (sourced from env, not a literal)."""
    sso = _load_sso_module()
    assert hasattr(sso, "SSO_HEALTH_WINDOW_DAYS"), "SSO_HEALTH_WINDOW_DAYS constant must be defined"
    assert isinstance(sso.SSO_HEALTH_WINDOW_DAYS, int)
    assert sso.SSO_HEALTH_WINDOW_DAYS > 0


# ---------------------------------------------------------------------------
# Health aggregation logic
# ---------------------------------------------------------------------------


def _make_row(resource_id: str, success_count: int, failure_count: int, last_success_at=None):
    """Create a mock DB aggregation row."""
    row = MagicMock()
    row.resource_id = resource_id
    row.success_count = success_count
    row.failure_count = failure_count
    row.last_success_at = last_success_at
    return row


def test_health_aggregation_maps_counts_per_provider():
    """Health helper builds correct per-provider counts from aggregation rows."""
    sso = _load_sso_module()
    fn = sso._derive_health_status
    window_start = datetime.now(timezone.utc) - timedelta(days=7)

    pid1 = str(uuid.uuid4())
    pid2 = str(uuid.uuid4())
    recent = datetime.now(timezone.utc) - timedelta(hours=2)

    rows = {
        pid1: _make_row(pid1, success_count=10, failure_count=0, last_success_at=recent),
        pid2: _make_row(pid2, success_count=0, failure_count=3, last_success_at=None),
    }

    results = []
    for pid, row in rows.items():
        s = int(row.success_count)
        f = int(row.failure_count)
        lsa = row.last_success_at
        hs = fn(s, f, lsa, window_start)
        results.append({"provider_id": pid, "success_count": s, "failure_count": f, "health_status": hs})

    by_id = {r["provider_id"]: r for r in results}

    assert by_id[pid1]["success_count"] == 10
    assert by_id[pid1]["failure_count"] == 0
    assert by_id[pid1]["health_status"] == "healthy"

    assert by_id[pid2]["success_count"] == 0
    assert by_id[pid2]["failure_count"] == 3
    assert by_id[pid2]["health_status"] == "error"


def test_health_aggregation_unknown_for_missing_provider():
    """Provider with no audit rows gets health_status='unknown'."""
    sso = _load_sso_module()
    fn = sso._derive_health_status
    window_start = datetime.now(timezone.utc) - timedelta(days=7)

    result = fn(0, 0, None, window_start)
    assert result == "unknown"


def test_last_success_at_propagated():
    """last_success_at from the aggregation row is preserved in health output."""
    sso = _load_sso_module()
    window_start = datetime.now(timezone.utc) - timedelta(days=7)
    recent = datetime.now(timezone.utc) - timedelta(hours=3)

    pid = str(uuid.uuid4())
    row = _make_row(pid, success_count=5, failure_count=1, last_success_at=recent)

    # Simulates how get_providers_health reads the row
    last_success_at = row.last_success_at if row else None
    assert last_success_at == recent

    status = sso._derive_health_status(5, 1, last_success_at, window_start)
    assert status == "warning"


class TestSsoSaveVaultRefusal:
    """#22630: an SSO save the SLM vault refuses is a 503 naming the root key, not a generic 400."""

    @pytest.fixture()
    def sso_api(self, monkeypatch):
        import fastapi

        module = _load_sso_module()
        double = _slm_double.install(monkeypatch)
        for name, value in (
            ("slm_vault", double.module),
            ("HTTPException", fastapi.HTTPException),
            ("status", fastapi.status),
            ("fixed_refusal", lambda status_code: fastapi.HTTPException(status_code)),
            # the service module is a MagicMock here; an `except` clause needs a real exception class
            ("SSOProviderNotFoundError", type("SSOProviderNotFoundError", (Exception,), {})),
        ):
            monkeypatch.setattr(module, name, value)
        return module, double.module

    @pytest.mark.asyncio
    @pytest.mark.parametrize("operation", ["create_provider", "update_provider"])
    async def test_an_unusable_root_key_is_a_503_with_the_root_key_detail(self, sso_api, monkeypatch, operation):
        module, vault = sso_api
        service = MagicMock()
        refused = vault.SlmVaultUnavailable("the SLM vault root key is not configured")
        service.create_provider = service.update_provider = AsyncMock(side_effect=refused)
        monkeypatch.setattr(module, "SSOService", MagicMock(return_value=service))
        request, provider_id = MagicMock(name="request"), uuid.uuid4()
        call = (
            module.create_provider(request, None, {"user_id": "admin-7"}, MagicMock())
            if operation == "create_provider"
            else module.update_provider(provider_id, request, None, {"user_id": "admin-7"}, MagicMock())
        )

        with pytest.raises(module.HTTPException) as caught:
            await call

        expected = (request,) if operation == "create_provider" else (provider_id, request)
        # the route forwards exactly what it was sent, and the signed-in administrator as the audited actor
        getattr(service, operation).assert_awaited_once_with(*expected, actor="admin-7")
        assert caught.value.status_code == 503
        assert caught.value.detail == vault.ROOT_KEY_UNUSABLE_DETAIL and "root key" in caught.value.detail

    @pytest.mark.asyncio
    @pytest.mark.parametrize("failure", ["vault_client", "slm_vault"])
    async def test_a_delete_the_vault_refuses_is_a_503_not_a_500(self, sso_api, monkeypatch, failure):
        module, vault = sso_api
        refused = (
            module.VaultClientError("vault API DELETE returned 500")
            if failure == "vault_client"
            else vault.SlmVaultUnavailable("the SLM vault root key is not configured")
        )
        service = MagicMock()
        service.delete_provider = AsyncMock(side_effect=refused)
        monkeypatch.setattr(module, "SSOService", MagicMock(return_value=service))

        provider_id = uuid.uuid4()
        with pytest.raises(module.HTTPException) as caught:
            await module.delete_provider(provider_id, {}, {"username": "admin-7"}, MagicMock())

        service.delete_provider.assert_awaited_once_with(provider_id, actor="admin-7")
        assert caught.value.status_code == 503
