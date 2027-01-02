# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one stubbing helper for tests that load an ``api/*.py`` module by path under a hollow ``services`` package.

Four tests each carried their own copy of ``_module`` and each stubbed ``services`` as an empty package, so every new
``services.*`` import in the module under test broke all of them one by one (#23461). They share this instead, and
:func:`load_role_settings` loads the REAL ``services/role_settings.py`` (the shared ``upsert_setting`` and the
provider registry) with only its three leaf dependencies stubbed.
"""

from __future__ import annotations

import importlib.util
import logging
import sys
import types

from autobot_shared.paths import project_root
from autobot_shared.security import redaction

_BACKEND = project_root() / "autobot-slm-backend"


class _SecretsUnavailable(RuntimeError):
    """Stands in for ``services.ansible_secrets.DeploySecretUnavailable``."""


async def _no_deploy_ref(_playbook_name: str) -> dict:
    return {}


def stub_module(monkeypatch, name: str, *, package: bool = True, **attrs) -> types.ModuleType:
    """Install ``name`` in ``sys.modules`` for the test; by default importable as a package parent (empty ``__path__``).

    ``package=False`` is a plain module, for the tests whose stubs never carry submodules.
    """
    module = types.ModuleType(name)
    if package:
        module.__path__ = []  # type: ignore[attr-defined]
    for attr, value in attrs.items():
        setattr(module, attr, value)
    monkeypatch.setitem(sys.modules, name, module)
    return module


def real_orm_import() -> types.ModuleType:
    """``tests/api/_real_orm_import.py``, loaded once by path under the name the ``tests/api`` files import it by.

    The harness stubs ``sqlalchemy`` and ``models.database`` as MagicMocks, so a test that needs a real ``Setting``
    row builds the module under test through ``import_modules_with_real_orm`` (#23461) instead of a copy of it.
    """
    loaded = sys.modules.get("_real_orm_import")
    if loaded is not None:
        return loaded
    spec = importlib.util.spec_from_file_location("_real_orm_import", _BACKEND / "tests/api/_real_orm_import.py")
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    sys.modules["_real_orm_import"] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


def _union_roles(node) -> list:
    """``services.inventory_builder._union_roles``'s contract: ``node.roles`` then ``node.detected_roles``, deduped."""
    return list(dict.fromkeys([*(node.roles or []), *(node.detected_roles or [])]))


def load_role_settings(monkeypatch) -> types.ModuleType:
    """The real ``services/role_settings.py``, loaded by path.

    Call it AFTER the test has stubbed ``sqlalchemy``, ``models.database`` and ``services``: the module binds
    them at import. Only ``autobot_shared.logging_manager``, ``services.ansible_secrets`` (no secret var names,
    no scanner hit), ``services.rollback_target`` (no deploy ref) and ``services.inventory_builder`` (its
    ``_union_roles``: declared then detected roles, deduped, as the real one) are stubbed here.
    """
    stub_module(monkeypatch, "autobot_shared.logging_manager", get_logger=logging.getLogger)
    # The real one, imported above: a caller may have stubbed ``autobot_shared`` as an empty package.
    monkeypatch.setitem(sys.modules, redaction.__name__, redaction)
    stub_module(
        monkeypatch,
        "services.ansible_secrets",
        _SECRET_TO_ANSIBLE_VAR={},
        DeploySecretUnavailable=_SecretsUnavailable,
        references_names=lambda *_args: False,
    )
    stub_module(monkeypatch, "services.rollback_target", deploy_ref_vars=_no_deploy_ref)
    stub_module(monkeypatch, "services.inventory_builder", _union_roles=_union_roles)
    spec = importlib.util.spec_from_file_location("services.role_settings", _BACKEND / "services/role_settings.py")
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    monkeypatch.setitem(sys.modules, "services.role_settings", module)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module
