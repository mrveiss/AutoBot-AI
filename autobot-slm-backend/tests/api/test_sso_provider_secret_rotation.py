# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A provider created through ``api/sso.py`` keeps its client secret in the SLM vault, and a rotation is read (#23216).

The route, ``SSOService``, ``SSOSecretsManager``, the rotation service and the vault's envelope are the real ones.
The vault's rows are in memory (``tests/test_slm_vault_double.py``); the users database is ``FakeAsyncSession``,
and the provider model is a plain object with the columns the response reads.
"""

from __future__ import annotations

import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import test_slm_vault_double as _slm_double  # tests/ is on sys.path via tests/conftest.py

from autobot_shared.testkit.module_loader import load_module_from_path
from testkit.fake_async_session import FakeAsyncSession

_BACKEND = Path(__file__).resolve().parents[2]
_BASE_SERVICE = _BACKEND.parent / "autobot_shared" / "user_management" / "base_service.py"
_ADMIN = {"username": "tester", "is_admin": True}


def _provider_row(**columns) -> SimpleNamespace:
    """The provider row as the model builds it, with the values the database fills in."""
    now = datetime.now(timezone.utc)
    return SimpleNamespace(id=None, last_sync_at=None, created_at=now, updated_at=now, **columns)


def _module(monkeypatch, name: str, **attributes) -> None:
    module = ModuleType(name)
    for key, value in attributes.items():
        setattr(module, key, value)
    monkeypatch.setitem(sys.modules, name, module)


def _load(monkeypatch, name: str, path: Path):
    """*path* as module *name* for this test only; what held the name before comes back afterwards."""
    monkeypatch.setitem(sys.modules, name, ModuleType(name))
    return load_module_from_path(name, path)


def _no_dependency() -> None:
    """A FastAPI dependency the test never resolves: it passes the values to the route itself."""


def _stand_ins(monkeypatch) -> None:
    """What the route and the service import besides the code under test."""
    _module(
        monkeypatch,
        "user_management.models.sso",
        SSOProvider=MagicMock(side_effect=_provider_row),
        SSOProviderType=MagicMock(),
        UserSSOLink=MagicMock(),
    )
    _module(monkeypatch, "user_management.models.role", Role=MagicMock())
    _module(monkeypatch, "user_management.models.user", User=MagicMock())
    _module(monkeypatch, "user_management.database", get_slm_db=_no_dependency)
    _module(monkeypatch, "api.sso_deps", get_audit_db=_no_dependency)
    _module(monkeypatch, "services.step_up_auth", require_step_up=_no_dependency)
    _module(monkeypatch, "services.auth", require_permission=lambda _permission: _no_dependency)


def _load_route(monkeypatch):
    """``api/sso.py`` over the real schemas, services and vault."""
    _stand_ins(monkeypatch)
    services = _BACKEND / "user_management" / "services"
    with _slm_double.import_seams():
        _load(monkeypatch, "user_management.schemas.sso", _BACKEND / "user_management" / "schemas" / "sso.py")
        _load(monkeypatch, "user_management.services.base_service", _BASE_SERVICE)
        for name in ("sso_secret_names", "sso_secrets", "sso_service"):
            _load(monkeypatch, f"user_management.services.{name}", services / f"{name}.py")
        rotation = _load(monkeypatch, "user_management.services.sso_rotation", services / "sso_rotation.py")
        monkeypatch.setattr(rotation, "_write_audit", AsyncMock())  # the audit row lives in another database
        return _load(monkeypatch, "_sso_route_23216", _BACKEND / "api" / "sso.py")


@pytest.mark.asyncio
async def test_the_consumer_resolves_the_rotated_client_secret(monkeypatch):
    vault = _slm_double.install(monkeypatch)
    route = _load_route(monkeypatch)
    session = FakeAsyncSession(assign_ids=uuid.uuid4, default_result=lambda _statement: list(session.added))
    first, second = "first-client-value", "second-client-value"  # pragma: allowlist secret
    request = route.SSOProviderCreate(
        provider_type="google", name="Example", config={"client_id": "abc", "client_secret": first}
    )

    created = await route.create_provider(request, _step_up={}, current_user=_ADMIN, db=session)

    name = f"sso:provider:{created.id}:client_secret"
    assert vault.names() == [name]
    assert session.added[0].config == {"client_id": "abc", "client_secret_ref": name}
    secrets = sys.modules["user_management.services.sso_secrets"].SSOSecretsManager(session)
    assert await secrets.retrieve_secret(created.id, "client_secret") == first

    body = route.SSORotateValueRequest(field="client_secret", new_value=second)
    await route.rotate_secret_value(created.id, body, _step_up={}, current_user=_ADMIN, db=session)

    assert await secrets.retrieve_secret(created.id, "client_secret") == second
    assert vault.names() == [name]
