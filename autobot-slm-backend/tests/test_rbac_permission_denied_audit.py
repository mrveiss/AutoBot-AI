# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Unit tests for _emit_permission_denied_audit (GH #10719).

Verifies that:
- A permission denial writes an AuditLog entry with the correct fields
  (user_id, action=PERMISSION_DENIED, resource_type=ENDPOINT, outcome="denied",
   permission in details, path in details).
- If the DB write raises, the function swallows the exception, logs an error,
  and does NOT propagate — the deny flow is unaffected.

Bootstrap strategy mirrors test_rbac_middleware_cache.py: stub heavy deps
into sys.modules before loading the module under test via importlib.
"""

import importlib.util
import logging
import sys
import types
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# Bootstrap — must happen before any import of rbac_middleware
# ---------------------------------------------------------------------------

_SLM_ROOT = Path(__file__).parent.parent

# #18088: the implementation is shared by both services now. These tests load it by
# path with stubbed deps, so they follow the file rather than this service's copy --
# which is a 29-line re-export shim and would make every assertion below vacuous.
_SHARED_MIDDLEWARE = _SLM_ROOT.parent / "autobot_shared" / "user_management" / "middleware" / "rbac_middleware.py"
_SHARED_ROOT = _SLM_ROOT.parent / "autobot_shared"

for _p in (str(_SLM_ROOT.parent), str(_SLM_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# #11794: snapshot sys.modules and FORCE the stubs below — in a whole-backend
# sweep the real fastapi/autobot_shared are already imported, and the guarded
# version of this bootstrap then mutated the REAL fastapi module's
# HTTPException/Request/status attributes, breaking every later test file that
# uses FastAPI at runtime (tests/test_redis_service_router.py).  Everything is
# rolled back right after the module under test is loaded.
_PRE_BOOTSTRAP_MODULES = dict(sys.modules)

_MOCK_NAMES = [
    "fastapi",
    "fastapi.exceptions",
    "fastapi.responses",
    "autobot_shared",
    "autobot_shared.redis_client",
    "autobot_shared.auth",
    "autobot_shared.auth.permissions",
    "user_management.services",
    "user_management.database",
    "user_management.config",
    # audit model — we supply a hand-rolled stub below
    "autobot_shared.user_management.models.audit",
    # #17225 D1: the one audit_logs row constructor; stubbed to build the _AuditLog below.
    "autobot_shared.user_management.audit_rows",
    "user_management.models",
    "user_management.models.base",
    # The shared audit counter rbac_middleware imports at module level (#14750).
    # Same reason as autobot_shared.logging_manager (#13312): the parent
    # `autobot_shared` here is a path-less MagicMock, so the import machinery
    # cannot walk down to a submodule. Pre-registering the FULL dotted name
    # works because _find_and_load returns early when the exact key is already
    # in sys.modules, so no parent resolution is attempted at all.
    "autobot_shared.monitoring.metrics.audit",
]
for _name in _MOCK_NAMES:
    sys.modules[_name] = MagicMock()

import http  # noqa: E402

_fastapi_mock = sys.modules["fastapi"]
_fastapi_mock.HTTPException = type("HTTPException", (Exception,), {"__init__": lambda s, **kw: None})
_fastapi_mock.Request = type("Request", (), {})
_fastapi_mock.status = http.HTTPStatus

# Provide just enough of the AuditLog model/constants for the module to import.
_audit_mod = sys.modules["autobot_shared.user_management.models.audit"]


class _AuditLog:
    """Minimal AuditLog stand-in captured by tests to inspect fields."""

    def __init__(self, **kwargs):
        for k, v in kwargs.items():
            setattr(self, k, v)


class _AuditAction:
    PERMISSION_DENIED = "permission_denied"


class _AuditResourceType:
    ENDPOINT = "endpoint"


_audit_mod.AuditLog = _AuditLog
_audit_mod.IdentityAuditAction = _AuditAction
_audit_mod.AuditResourceType = _AuditResourceType
sys.modules["autobot_shared.user_management.audit_rows"].audit_row = lambda **kwargs: _AuditLog(**kwargs)

# autobot_shared.logging_manager / .ssot_constants are imported by rbac_middleware
# but were missing from _MOCK_NAMES (#13312): a bare MagicMock has no submodule
# for either, so exec_module() below raised ModuleNotFoundError *before* the
# restore block ran, permanently leaving sys.modules["autobot_shared"] as a
# path-less MagicMock for the rest of the pytest session — every later test file
# that does a real `from autobot_shared.X import Y` then failed the same way.
# get_logger must resolve to the real stdlib logging.getLogger (not a MagicMock):
# rbac_middleware.py's module-level `logger = get_logger(__name__)` is then a
# genuine stdlib Logger, so logger.error(...) reaches caplog. A MagicMock logger
# swallows every call silently, so test_db_failure_logs_error (which asserts on
# caplog.records) could never pass with the old stub (#13312).
_logging_manager_mod = MagicMock()
_logging_manager_mod.get_logger = logging.getLogger
sys.modules["autobot_shared.logging_manager"] = _logging_manager_mod
_ssot_constants_mod = MagicMock()
_ssot_constants_mod.TTL_5_MINUTES = 300
sys.modules["autobot_shared.ssot_constants"] = _ssot_constants_mod

# #18338: the middleware scopes DB grants with the import-free grant_scope module. Load it
# for real under its full name (a path-less MagicMock parent cannot be walked); the
# restore block below removes it again with every other bootstrap key.
_GRANT_SCOPE_SPEC = importlib.util.spec_from_file_location(
    "autobot_shared.user_management.grant_scope", _SHARED_ROOT / "user_management" / "grant_scope.py"
)
sys.modules[_GRANT_SCOPE_SPEC.name] = importlib.util.module_from_spec(_GRANT_SCOPE_SPEC)
_GRANT_SCOPE_SPEC.loader.exec_module(sys.modules[_GRANT_SCOPE_SPEC.name])

# #24624: the listener waits through the shared helper. Load it for real, with its one
# setting given, so no pydantic settings are read.
_redis_config_mod = MagicMock()
_redis_config_mod.SOCKET_TIMEOUT_S = 5.0
sys.modules["autobot_shared.redis_management.config"] = _redis_config_mod
_SUBSCRIPTION_SPEC = importlib.util.spec_from_file_location(
    "autobot_shared.redis_subscription", _SHARED_ROOT / "redis_subscription.py"
)
sys.modules[_SUBSCRIPTION_SPEC.name] = importlib.util.module_from_spec(_SUBSCRIPTION_SPEC)
_SUBSCRIPTION_SPEC.loader.exec_module(sys.modules[_SUBSCRIPTION_SPEC.name])

# Load the module under test. The restore block MUST run even if exec_module()
# raises, or a bad stub here (or a future import added to rbac_middleware.py)
# leaks these MagicMocks into every test collected afterward (#13312).
try:
    _SPEC = importlib.util.spec_from_file_location(
        "user_management.middleware.rbac_middleware",
        _SHARED_MIDDLEWARE,
    )
    _rbac_mod: types.ModuleType = types.ModuleType(_SPEC.name)
    _SPEC.loader.exec_module(_rbac_mod)
finally:
    # #11794: restore the pre-bootstrap sys.modules state (see snapshot above).
    for _k in list(sys.modules):
        if _k not in _PRE_BOOTSTRAP_MODULES:
            del sys.modules[_k]
        elif sys.modules[_k] is not _PRE_BOOTSTRAP_MODULES[_k]:
            sys.modules[_k] = _PRE_BOOTSTRAP_MODULES[_k]
    del _PRE_BOOTSTRAP_MODULES


def _wired(db_session_context=None, user_service_cls=None):
    """Inject fakes through the middleware's seam (#18088) -- it imports no service module."""
    return patch.object(
        _rbac_mod,
        "_dependencies",
        _rbac_mod.RBACDependencies(
            db_session_context=db_session_context or MagicMock(),
            user_service_cls=user_service_cls or MagicMock(),
            tenant_context_cls=MagicMock(),
            get_deployment_config=MagicMock(),
        ),
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_session_ctx(session):
    """Return an async context manager that yields *session*."""
    ctx = MagicMock()
    ctx.__aenter__ = AsyncMock(return_value=session)
    ctx.__aexit__ = AsyncMock(return_value=False)
    return ctx


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestEmitPermissionDeniedAudit:
    @pytest.mark.asyncio
    async def test_writes_audit_entry_with_correct_fields(self):
        """A denied permission call persists an AuditLog with the right field values."""
        user_id = uuid.uuid4()
        permission = "agents.write"
        path = "/api/agents"
        ip = "10.0.0.1"
        ua = "pytest/1.0"

        added_entries = []

        session = MagicMock()
        session.add = MagicMock(side_effect=added_entries.append)

        with _wired(db_session_context=MagicMock(return_value=_make_session_ctx(session))):
            await _rbac_mod._emit_permission_denied_audit(user_id, permission, path, ip_address=ip, user_agent=ua)

        assert len(added_entries) == 1
        entry = added_entries[0]
        assert entry.user_id == user_id
        assert entry.action == "permission_denied"
        assert entry.resource_type == "endpoint"
        assert entry.outcome == "denied"
        assert entry.details["permission"] == permission
        assert entry.details["path"] == path
        assert entry.ip_address == ip
        assert entry.user_agent == ua

    @pytest.mark.asyncio
    async def test_db_failure_is_swallowed_and_does_not_propagate(self):
        """If the DB session raises, _emit_permission_denied_audit catches it silently."""
        user_id = uuid.uuid4()

        broken_ctx = MagicMock()
        broken_ctx.__aenter__ = AsyncMock(side_effect=RuntimeError("DB connection lost"))
        broken_ctx.__aexit__ = AsyncMock(return_value=False)

        # Must NOT raise — the deny flow must be unaffected
        with _wired(db_session_context=MagicMock(return_value=broken_ctx)):
            await _rbac_mod._emit_permission_denied_audit(user_id, "agents.read", "/api/x")

    @pytest.mark.asyncio
    async def test_db_failure_logs_error(self, caplog):
        """A DB failure is logged at ERROR level (not silently swallowed without trace)."""
        import logging

        user_id = uuid.uuid4()

        broken_ctx = MagicMock()
        broken_ctx.__aenter__ = AsyncMock(side_effect=OSError("timeout"))
        broken_ctx.__aexit__ = AsyncMock(return_value=False)

        with _wired(db_session_context=MagicMock(return_value=broken_ctx)):
            with caplog.at_level(logging.ERROR):
                await _rbac_mod._emit_permission_denied_audit(user_id, "admin.system", "/admin")

        assert any("failed to persist permission-denied audit entry" in r.message for r in caplog.records)

    @pytest.mark.asyncio
    async def test_none_user_id_is_accepted(self):
        """user_id=None (e.g. anonymous) must not crash the audit call."""
        added_entries = []
        session = MagicMock()
        session.add = MagicMock(side_effect=added_entries.append)

        with _wired(db_session_context=MagicMock(return_value=_make_session_ctx(session))):
            await _rbac_mod._emit_permission_denied_audit(None, "users.read", "/api/users")

        assert len(added_entries) == 1
        assert added_entries[0].user_id is None

    @pytest.mark.asyncio
    async def test_optional_fields_default_to_none(self):
        """ip_address and user_agent default to None when not supplied."""
        added_entries = []
        session = MagicMock()
        session.add = MagicMock(side_effect=added_entries.append)

        with _wired(db_session_context=MagicMock(return_value=_make_session_ctx(session))):
            await _rbac_mod._emit_permission_denied_audit(uuid.uuid4(), "reports.view", "/reports")

        entry = added_entries[0]
        assert entry.ip_address is None
        assert entry.user_agent is None

    @pytest.mark.asyncio
    async def test_org_id_is_recorded_on_entry(self):
        """org_id passed by the caller is written to the AuditLog row."""
        user_id = uuid.uuid4()
        org_id = uuid.uuid4()

        added_entries = []
        session = MagicMock()
        session.add = MagicMock(side_effect=added_entries.append)

        with _wired(db_session_context=MagicMock(return_value=_make_session_ctx(session))):
            await _rbac_mod._emit_permission_denied_audit(user_id, "admin.read", "/admin", org_id=org_id)

        assert len(added_entries) == 1
        assert added_entries[0].org_id == org_id

    @pytest.mark.asyncio
    async def test_none_org_id_is_accepted(self):
        """org_id=None (platform-level or anonymous context) must not crash the audit call."""
        added_entries = []
        session = MagicMock()
        session.add = MagicMock(side_effect=added_entries.append)

        with _wired(db_session_context=MagicMock(return_value=_make_session_ctx(session))):
            await _rbac_mod._emit_permission_denied_audit(uuid.uuid4(), "users.write", "/api/users", org_id=None)

        assert len(added_entries) == 1
        assert added_entries[0].org_id is None
