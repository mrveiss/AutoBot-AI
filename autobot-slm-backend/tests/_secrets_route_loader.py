# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Load ``api/secrets.py`` with real fastapi/pydantic and a real ``models/schemas.py`` (#11719, #22630).

Moved from ``tests/api/test_apply_secrets.py`` so every test of the secrets route shares one
loader (the ``_bi_dashboard_loader`` pattern, #22157). Registered by ``tests/conftest.py``
under ``_slm_secrets_route_loader``.

``autobot-slm-backend/conftest.py`` pre-stubs ``config``/``models``/``services`` as SHARED
MagicMocks for the whole session (#3499), so a bare ``exec_module`` of the route binds
``models.schemas.SecretResponse`` to a MagicMock and FastAPI refuses the ``response_model``.
This swaps in throwaway per-load stand-ins, real-loads ``models/schemas.py``, and restores
whatever was registered before on exit, so nothing leaks into later test files.
"""

import importlib.util
import sys
import types
from unittest.mock import MagicMock

import autobot_shared.http_refusal  # noqa: F401 -- real before the stubs, so the route answers with the real texts
import autobot_shared.llm_provider_key_names  # noqa: F401 -- real before the stubs: the route reads the real names
from autobot_shared.auth import permissions
from autobot_shared.paths import project_root

# The real enums (a dependency-free module models.database re-exports), so models/schemas.py builds
# its enum fields against genuine types; no stand-in declaration (#6973).
from status_enums import BackupServiceType, NodeStatus

_BACKEND_ROOT = project_root() / "autobot-slm-backend"

#: Every sys.modules key a load writes; snapshotted before and restored after.
_STUB_MODULE_NAMES = (
    "sqlalchemy",
    "sqlalchemy.ext",
    "sqlalchemy.ext.asyncio",
    "models",
    "models.database",
    "models.schemas",
    "models.schemas_secrets",
    "services",
    "services.auth",
    "services.database",
    "services.encryption",
    "services.ansible_secrets",
    "services.hf_token_validator",
    "services.system_secrets_vault",
    "services.playbook_executor",
    "services.slm_secret_migration",  # api/secrets.py imports the approved-migration service (#22630)
    "services.slm_approval_client",  # ...and the approval client's refusal type
    "services.api_key_pepper",  # api/secrets.py imports HMAC_PEPPER_KEY + invalidate_pepper_cache (#16299)
    "autobot_shared",
    "autobot_shared.auth",
    "autobot_shared.auth.permissions",
    # #22630: the route catches the main backend vault client's error when it removes an earlier copy.
    "user_management",
    "user_management.services",
    "user_management.services.vault_client",
)


class _Permission:
    SECURITY_MANAGE = "security:manage"


class VaultClientError(Exception):
    """A real exception class: the route catches it, so a MagicMock would never match (#22630)."""


def _vault_client_module() -> types.ModuleType:
    module = types.ModuleType("user_management.services.vault_client")
    module.VaultClientError = VaultClientError
    return module


def _install_stubs() -> None:
    for name in _STUB_MODULE_NAMES:
        sys.modules[name] = MagicMock()
    sys.modules["user_management.services.vault_client"] = _vault_client_module()
    sys.modules["autobot_shared.auth.permissions"].Permission = _Permission
    database = sys.modules["models.database"]
    database.Node = MagicMock()
    database.SystemSecret = MagicMock()
    database.NodeStatus = NodeStatus
    database.BackupServiceType = BackupServiceType
    sys.modules["services.ansible_secrets"]._DEPENDENT_ROLES_BY_KEY = {"hf_token": ["tts-worker"]}


def _real_load_schemas() -> None:
    """Real ``models/schemas*.py`` so ``response_model=SecretResponse`` etc. are genuine pydantic models."""
    for name in ("schemas", "schemas_secrets"):
        spec = importlib.util.spec_from_file_location(f"models.{name}", _BACKEND_ROOT / "models" / f"{name}.py")
        schemas = importlib.util.module_from_spec(spec)
        schemas.__package__ = "models"
        sys.modules[f"models.{name}"] = schemas
        spec.loader.exec_module(schemas)
        setattr(sys.modules["models"], name, schemas)


def load_secrets_route(module_name: str, require_permission=None):
    """``api/secrets.py`` loaded under *module_name*; every stub it needed is removed again on return.

    With *require_permission* (the real gate's factory) the routes are guarded by it and the real permissions.
    """
    import fastapi  # noqa: F401
    import pydantic  # noqa: F401
    import typing_extensions  # noqa: F401 — must stay real; fastapi's own compat layer uses it

    saved = {name: sys.modules.get(name) for name in _STUB_MODULE_NAMES}
    try:
        _install_stubs()
        if require_permission is not None:
            sys.modules["services.auth"].require_permission = require_permission
            sys.modules["autobot_shared.auth.permissions"] = permissions
        _real_load_schemas()
        spec = importlib.util.spec_from_file_location(module_name, _BACKEND_ROOT / "api" / "secrets.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        for name, original in saved.items():
            if original is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = original
