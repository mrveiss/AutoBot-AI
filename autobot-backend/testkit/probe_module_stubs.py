# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Scoped stubs for importing ``api.batch_jobs`` / ``api.long_running_operations`` (#23287).

Both probe modules pull dependency chains that are not importable in the CI
venv as-is, so the tests that import them need stand-ins for ``utils.error_catalog``,
``auth_middleware``, the redis client and friends. Those stand-ins used to be
installed at collection time and never removed; a stub ``autobot_shared.redis_client``
(``get_async_redis_client`` returning None) then outlived its file and was bound
by ``chat_workflow.manager`` when that was imported later.

:class:`ProbeModuleStubs` installs them for the duration of a ``with`` block (or a
decorated test) and puts ``sys.modules`` back afterwards, **including every
first-party module imported while the stubs were live** -- those hold references
to the stub objects. Third-party modules loaded in the window are kept: they bind
no stub, and evicting them is the #18618 trap (``patch.dict`` around an import
evicts everything the import loaded and splits identity for other holders).
"""

from __future__ import annotations

import contextlib
import importlib
import sys
import types
from pathlib import Path
from typing import Any, Callable, Optional
from unittest.mock import AsyncMock, MagicMock

from autobot_shared.paths import project_root
from testkit.module_stubs import ImportSnapshot, StubSet, install_error_boundaries_stub

_REPO_ROOT = project_root().resolve()
_BACKEND_ROOT = _REPO_ROOT / "autobot-backend"
_STUB_ROOTS = ("api", "utils", "auth_middleware", "autobot_shared", "constants")


def _is_first_party(module: Any) -> bool:
    """A module defined in this repo; never one from site-packages.

    A module whose ``__file__`` is not a string (namespace package, builtin,
    hand-built stand-in) is by definition not file-backed, so it is treated as a
    stand-in and owned -- this is exactly the ``not _is_real_module(module)`` answer,
    stated without the private helper.
    """
    path = getattr(module, "__file__", None)
    if not isinstance(path, str):
        return True
    resolved = Path(path).resolve()
    return _REPO_ROOT in resolved.parents and "site-packages" not in resolved.parts


def _stub_module(name: str, package: bool, attrs: dict) -> types.ModuleType:
    mod = types.ModuleType(name)
    if package:
        mod.__path__ = []  # type: ignore[attr-defined]
    mod.__package__ = name if package else name.rpartition(".")[0]
    for key, value in attrs.items():
        setattr(mod, key, value)
    shared = MagicMock()
    mod.__getattr__ = lambda attr: shared  # type: ignore[attr-defined]
    return mod


def _put_missing(stubs: StubSet, name: str, package: bool = False, **attrs: Any) -> None:
    """Install a stub for *name* unless something (real or stub) already occupies it."""
    if name not in sys.modules:
        stubs.install_module(name, _stub_module(name, package, attrs))


def _install_redis_stub(stubs: StubSet) -> None:
    if "autobot_shared.redis_client" in sys.modules:
        return
    rc = types.ModuleType("autobot_shared.redis_client")
    rc.__package__ = "autobot_shared"
    rc.get_async_redis_client = AsyncMock(return_value=None)  # type: ignore[attr-defined]
    rc.get_redis_client = MagicMock(return_value=None)  # type: ignore[attr-defined]
    stubs.install_module("autobot_shared.redis_client", rc)


def _install_shared_stubs(stubs: StubSet) -> None:
    _put_missing(stubs, "utils", package=True)
    _put_missing(stubs, "utils.error_catalog", get_error=MagicMock())
    _put_missing(stubs, "utils.catalog_http_exceptions", raise_auth_error=MagicMock(), raise_http_error=MagicMock())
    _put_missing(stubs, "auth_middleware", get_current_user=MagicMock())
    _put_missing(
        stubs,
        "autobot_shared.redis_management.config",
        package=True,
        REDIS_DATABASES=MagicMock(),
        DEFAULT_MAX_CONNECTIONS=20,
    )
    _install_redis_stub(stubs)
    _put_missing(stubs, "autobot_shared.models", package=True)
    _put_missing(stubs, "autobot_shared.models.pagination", PaginationParams=MagicMock())
    _put_missing(stubs, "autobot_shared.security", package=True)
    _put_missing(stubs, "autobot_shared.security.path_validator", validate_path=MagicMock())


def _install_error_boundaries(stubs: StubSet) -> None:
    """Run the canonical error_boundaries installer, then take ownership of what it added."""
    name = "autobot_shared.error_boundaries"
    if name in sys.modules:
        return
    install_error_boundaries_stub()
    stubs.install_module(name, sys.modules.pop(name))


def _install_constants_stubs(stubs: StubSet) -> None:
    _put_missing(stubs, "constants", package=True)
    _put_missing(
        stubs,
        "constants.path_constants",
        PATH=types.SimpleNamespace(PROJECT_ROOT="/tmp"),  # nosec B108  # test/controlled code uses tmpdir intentionally
    )
    _put_missing(stubs, "constants.threshold_constants", TimingConstants=MagicMock())


def _load_schemas_workflows(stubs: StubSet, fallback: Optional[Callable[[], types.ModuleType]]) -> None:
    """Real-load ``api.schemas_workflows`` (#12463); use *fallback*'s stub only if that fails."""
    if "api.schemas_workflows" in sys.modules:
        return
    try:
        stubs.real_load("api.schemas_workflows", _BACKEND_ROOT / "api" / "schemas_workflows.py")
    except Exception:
        if fallback is None:
            raise
        stubs.install_module("api.schemas_workflows", fallback())


class ProbeModuleStubs(contextlib.ContextDecorator):
    """Context manager / decorator: the probe-import stubs live only inside it."""

    def __init__(self, schemas_fallback: Optional[Callable[[], types.ModuleType]] = None) -> None:
        self._fallback = schemas_fallback
        self._stubs = StubSet()
        self._snap = ImportSnapshot(loaded=set(), package_attrs={})
        self._probes_before: Optional[dict] = None

    def _install_all(self) -> None:
        _install_shared_stubs(self._stubs)
        _install_error_boundaries(self._stubs)
        _load_schemas_workflows(self._stubs, self._fallback)
        _install_constants_stubs(self._stubs)

    def __enter__(self) -> "ProbeModuleStubs":
        roots = set(_STUB_ROOTS) | {k.partition(".")[0] for k, m in list(sys.modules.items()) if _is_first_party(m)}
        self._snap = self._stubs.snapshot(roots)
        health = sys.modules.get("api.system_health")
        self._probes_before = dict(health._PROBES) if health is not None and hasattr(health, "_PROBES") else None
        try:
            self._install_all()
        except BaseException:
            # Python never calls __exit__ when __enter__ raises: roll back here.
            self._teardown()
            raise
        return self

    def _should_own(self, key: str, module: Any) -> bool:
        return not self._stubs.owns(key) and _is_first_party(module)

    def _restore_probes(self) -> None:
        """Undo registrations an import made on an ``api.system_health`` that was loaded before us."""
        health = sys.modules.get("api.system_health")
        if self._probes_before is not None and health is not None and hasattr(health, "_PROBES"):
            health._PROBES.clear()
            health._PROBES.update(self._probes_before)
        self._probes_before = None

    def _teardown(self) -> None:
        try:
            self._stubs.own_imported_since(self._snap, self._should_own)
        finally:
            try:
                self._stubs.restore()
            finally:
                self._restore_probes()

    def __exit__(self, *exc: Any) -> None:
        self._teardown()


def import_probe_module(name: str) -> types.ModuleType:
    """Import ``api.<name>`` against the stubs, then restore ``sys.modules`` and return the module.

    For source-inspection tests that only need the module object (``inspect.getsource``):
    nothing the import loaded stays in ``sys.modules``.
    """
    with ProbeModuleStubs():
        return importlib.import_module(f"api.{name}")
