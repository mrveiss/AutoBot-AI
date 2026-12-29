# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The two SSO config re-seal routes: who may call them, how a refusal is answered, what is audited (#20744).

``api/sso.py`` is loaded by path with real FastAPI and real schemas; its services are stand-ins.
"""

import asyncio
import importlib.util
import sys
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

_SLM_ROOT = Path(__file__).resolve().parents[2]
_ROUTES = ("/sso-providers/config-reseal/proposals", "/sso-providers/config-reseal/run")


class _Refused(Exception):
    def __init__(self, status_code: int, reason: str):
        super().__init__(reason)
        self.status_code = status_code
        self.reason = reason


async def _session_dependency() -> None:
    return None


async def _step_up() -> dict:
    return {}


def _require_permission(permission):
    async def _checked() -> dict:
        return {}

    _checked.permission = permission
    return _checked


def _load(monkeypatch, name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)
    return module


def _stand_in(monkeypatch, name: str, **attributes) -> ModuleType:
    module = ModuleType(name)
    module.__dict__.update(attributes)
    monkeypatch.setitem(sys.modules, name, module)
    return module


@pytest.fixture
def sso(monkeypatch):
    """``api/sso.py`` over stand-in services; ``apply`` and ``propose`` are the re-seal service's two calls."""
    for name in (
        "sqlalchemy",
        "sqlalchemy.ext",
        "sqlalchemy.ext.asyncio",
        "models",
        "models.database",
        "services",
        "services.slm_vault",
        "services.database",
        "user_management",
        "user_management.schemas",
        "user_management.services",
        "user_management.services.base_service",
    ):
        monkeypatch.setitem(sys.modules, name, MagicMock())
    error = type("Unused", (Exception,), {})
    _stand_in(monkeypatch, "user_management.services.sso_service", SSOProviderNotFoundError=error,
              SSOService=MagicMock(), SSOServiceError=error)  # fmt: skip
    _stand_in(monkeypatch, "user_management.services.vault_client", VaultClientError=error)
    _stand_in(monkeypatch, "api.sso_deps", get_audit_db=_session_dependency)
    _stand_in(monkeypatch, "user_management.database", get_slm_db=_session_dependency)
    _stand_in(monkeypatch, "services.auth", require_permission=_require_permission)
    _stand_in(monkeypatch, "services.step_up_auth", require_step_up=_step_up)
    _stand_in(monkeypatch, "services.slm_approval_client", ApprovalRefused=_Refused)
    service = _stand_in(monkeypatch, "services.sso_config_reseal", apply_sso_reseal=AsyncMock(),
                        propose_sso_reseal=AsyncMock())  # fmt: skip
    _load(monkeypatch, "user_management.schemas.sso", _SLM_ROOT / "user_management" / "schemas" / "sso.py")
    module = _load(monkeypatch, "_sso_api_reseal_under_test", _SLM_ROOT / "api" / "sso.py")
    return SimpleNamespace(module=module, apply=service.apply_sso_reseal, propose=service.propose_sso_reseal)


@pytest.mark.parametrize("path", _ROUTES, ids=["propose", "run"])
def test_each_route_needs_a_recent_sign_in_and_the_security_permission(sso, path):
    from autobot_shared.auth.permissions import Permission

    route = next(r for r in sso.module.router.routes if r.path == path)
    calls = [dependency.call for dependency in route.dependant.dependencies]
    assert _step_up in calls
    assert Permission.SECURITY_MANAGE in [getattr(call, "permission", None) for call in calls]


def _call(sso, step: str):
    user = {"user_id": "admin-1"}
    if step == "propose":
        return asyncio.run(sso.module.propose_provider_config_reseal(_step_up={}, current_user=user))
    body = SimpleNamespace(approval_id=uuid.uuid4())
    return asyncio.run(sso.module.run_provider_config_reseal(body=body, _step_up={}, current_user=user, db=object()))


@pytest.mark.parametrize("step", ["propose", "run"])
@pytest.mark.parametrize("code", [403, 409, 503])
def test_a_refusal_is_answered_with_its_status_and_reason(sso, step, code):
    sso.propose.side_effect = sso.apply.side_effect = _Refused(code, "nothing was changed")
    with pytest.raises(HTTPException) as answered:
        _call(sso, step)
    assert answered.value.status_code == code and answered.value.detail == "nothing was changed"


def test_the_answer_carries_the_count_of_unrecorded_audit_results(sso):
    sso.apply.return_value = SimpleNamespace(resealed=3, unchanged=1, unrecorded=2, failed=["p:client_secret"])
    answer = _call(sso, "run")
    assert (answer.resealed, answer.unchanged, answer.unrecorded, answer.failed) == (3, 1, 2, ["p:client_secret"])


def test_an_audit_entry_names_actor_approval_provider_and_field(sso, monkeypatch):
    written = AsyncMock()

    @asynccontextmanager
    async def _session():
        yield "audit-session"

    _stand_in(monkeypatch, "api.security", create_audit_log=written)
    _stand_in(monkeypatch, "services.database", db_service=SimpleNamespace(session=_session))
    approval_id, provider_id = uuid.uuid4(), uuid.uuid4()
    asyncio.run(sso.module._reseal_recorder("admin-1", approval_id)(provider_id, "client_secret", "failed"))
    entry = written.await_args.kwargs
    assert (entry["user_id"], entry["resource_id"], entry["success"]) == ("admin-1", str(provider_id), False)
    assert entry["extra_data"] == {"field": "client_secret", "state": "failed", "approval_id": str(approval_id)}


@pytest.mark.parametrize(
    ("claims", "actor"),
    [({"sub": "ada", "role": "admin"}, "ada"), ({"sub": "s", "user_id": 7}, "7"), ({"role": "admin"}, None)],
)
def test_the_actor_is_the_administrator_the_token_names(sso, claims, actor):
    assert sso.module._actor_id(claims) == actor
