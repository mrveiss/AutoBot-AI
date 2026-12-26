# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Load an ``autobot-backend/api`` module by path with its heavy import chain cut at one seam (#22192, #11833).

Order-independence: when autobot-slm-backend tests share the pytest process, its conftest pre-populates
``sys.modules`` with same-named stand-ins (a hollow ``api`` bound to the SLM api/ directory, MagicMock
``models`` / ``user_management`` that are not packages), so real-loading ``api/files.py`` and its
``from api.schemas_system import ...`` chain resolves against the wrong tree. The callers only exercise
code that does not need that chain, so it is cut instead: the ambient ``api`` subtree is displaced, a
synthetic ``api.schemas_system`` answers every name with an empty real ``BaseModel`` subclass (FastAPI
validates ``response_model=`` at decoration time, so a MagicMock is not an option), and the ambient state
is restored afterwards so the loader never becomes a polluter in turn.
"""

from __future__ import annotations

import sys
import types
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator
from unittest.mock import MagicMock

from pydantic import BaseModel

from autobot_shared.testkit.module_loader import load_module_from_path

#: ``autobot-backend/api``: the tree the hollow ``api`` package resolves its real submodules against.
_BACKEND_API_DIR = Path(__file__).resolve().parent.parent / "api"

_STUB_NAMES = (
    "config",
    "config.manager",
    "services",
    "services.auth",
    "auth_middleware",
    "utils",
    "utils.error_handling",
    "utils.path_validation",
    "models",
)


def _is_api(name: str) -> bool:
    return name == "api" or name.startswith("api.")


def _install_api_stubs() -> None:
    """A hollow ``api`` package plus ``api.schemas_system`` whose attributes are empty BaseModels.

    The package's ``__init__`` never runs, but its path is the backend's own ``api/`` directory, so a light
    sibling the loaded module imports (``api.files_admin_paths``, ``api.schemas_admin_files``: files.py's own
    split, #22142) loads for real from the right tree; ``api.schemas_system`` is already in ``sys.modules``
    as the stand-in, so the heavy chain stays cut. ``_restore`` removes every ``api.*`` loaded here.
    """
    api_pkg = types.ModuleType("api")
    api_pkg.__path__ = [str(_BACKEND_API_DIR)]  # type: ignore[attr-defined]
    api_pkg.__package__ = "api"
    api_pkg.__spec__ = None
    sys.modules["api"] = api_pkg
    schemas_stub = types.ModuleType("api.schemas_system")
    schema_cache: dict = {}

    def _make_schema(name: str):
        if name.startswith("__"):
            raise AttributeError(name)
        return schema_cache.setdefault(name, type(name, (BaseModel,), {}))

    schemas_stub.__getattr__ = _make_schema  # type: ignore[attr-defined]  # PEP 562
    sys.modules["api.schemas_system"] = schemas_stub
    api_pkg.schemas_system = schemas_stub  # type: ignore[attr-defined]


def _restore(saved: dict, saved_api: dict) -> None:
    for name in [k for k in sys.modules if _is_api(k)]:
        del sys.modules[name]
    sys.modules.update(saved_api)
    for name, original in saved.items():
        if original is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = original


@contextmanager
def _api_chain_cut(config_stub: types.ModuleType | None) -> Iterator[None]:
    saved = {n: sys.modules.get(n) for n in _STUB_NAMES}
    saved_api = {n: m for n, m in sys.modules.items() if _is_api(n)}
    try:
        for name in saved_api:
            del sys.modules[name]
        _install_api_stubs()
        for name in _STUB_NAMES:
            sys.modules.setdefault(name, config_stub if name == "config" and config_stub else MagicMock())
        yield
    finally:
        _restore(saved, saved_api)


def load_api_module(mod_name: str, path: Path, *, config_stub: types.ModuleType | None = None) -> types.ModuleType:
    """Execute *path* as *mod_name* (left in ``sys.modules``) with the api import chain cut.

    *config_stub* replaces the ``config`` MagicMock when a test needs a real, typed ``config_manager``.
    """
    with _api_chain_cut(config_stub):
        return load_module_from_path(mod_name, path)
