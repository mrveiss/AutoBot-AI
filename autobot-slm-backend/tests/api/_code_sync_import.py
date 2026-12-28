# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Shared import helper for the ``test_code_sync_*`` unit tests (#12572).

Dev-host / combined-run problem
-------------------------------
The root conftest (#3499) stubs ``models`` and ``models.schemas`` as
``MagicMock``s.  ``api/code_sync.py`` decorates routes with
``response_model=CodeSyncStatusResponse`` (etc.), and FastAPI validates the
response model against a real Pydantic type *at decoration time* — a MagicMock
raises ``FastAPIError`` during module import (i.e. at pytest collection).

Each test file therefore installs minimal real ``BaseModel`` stand-ins for
``models.schemas`` before importing ``api.code_sync``, then restores the
original ``models`` entries so the stand-ins never leak into later-collected
directories (#11794 — ``tests/services`` real-loads ``services/auth.py`` whose
``from models.schemas import TokenResponse`` must not see our narrow stubs).

Why a shared helper (the #12572 leak)
-------------------------------------
``tests/services/conftest.py`` swaps the ``models`` MagicMock for a real hollow
``ModuleType`` package (so real submodules import).  When ``tests/api`` and
``tests/services`` are collected together, that conftest runs first, so by the
time a ``test_code_sync_*`` file is collected ``sys.modules["models"]`` is a
plain module — not a MagicMock.  The per-file guards keyed on
``isinstance(models, MagicMock)`` then evaluate ``False`` and skip installing
the stand-ins, while ``models.schemas`` is *still* a MagicMock → the three
files fail collection order-dependently.

This helper keys the decision on ``models.schemas`` (the object actually used
by the router), AST-derives the class list from ``api/code_sync.py`` so it can
never rot, forces a fresh ``api.code_sync`` import when it installs stand-ins,
and restores the original ``models`` entries afterwards.

The stand-ins carry the fields of the real classes (#14006)
-----------------------------------------------------------
A stand-in without fields silently dropped everything an endpoint gave it, so no
test could assert what an endpoint returns. The names and plain defaults are now
read from the source under ``models/``. The types are not: a test may pass a mock
for a value, and a required field left out is ``None``.

A test that reads an answer calls ``bind_stand_ins`` first: several test files put
``dict`` in place of the models before they import ``api.code_sync``, and the module
stays cached with what its first importer gave it.
"""

from __future__ import annotations

import ast
import importlib
import importlib.util
import sys
import types
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

from autobot_shared.paths import project_root

if TYPE_CHECKING:
    import pytest

_BACKEND_ROOT = project_root() / "autobot-slm-backend"
_CODE_SYNC_SRC = _BACKEND_ROOT / "api" / "code_sync.py"
_MODELS_DIR = _BACKEND_ROOT / "models"
_DEPLOYED_DIR_RESOLVER_SRC = _BACKEND_ROOT / "services" / "deployed_dir_resolver.py"


def _schema_class_names() -> list[str]:
    """Every name imported ``from models.schemas`` in api/code_sync.py.

    AST-derived (not hand-maintained) so a new schema import can never rot the
    stand-in list — same rot-proof pattern the root conftest uses for the
    ``services.*`` stubs (#11575, #11794).
    """
    tree = ast.parse(_CODE_SYNC_SRC.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "models.schemas":
            names |= {alias.name for alias in node.names}
    return sorted(names)


def _model_classes(models_dir: Path = _MODELS_DIR) -> dict[str, ast.ClassDef]:
    """Every class at the top of a file under ``models/``, by name."""
    classes: dict[str, ast.ClassDef] = {}
    for source in sorted(models_dir.glob("*.py")):
        tree = ast.parse(source.read_text(encoding="utf-8"))
        classes.update({node.name: node for node in tree.body if isinstance(node, ast.ClassDef)})
    return classes


def _plain_default(value: ast.expr | None) -> Any:
    """The default written in the source, or ``None`` for a required field and for one that is computed."""
    if isinstance(value, ast.Call):  # Field(...)
        named = {keyword.arg: keyword.value for keyword in value.keywords}
        value = value.args[0] if value.args else named.get("default")
    try:
        default = ast.literal_eval(value) if value is not None else None
    except ValueError:
        return None
    return None if default is ... else default


def _stand_in(name: str, classes: dict[str, ast.ClassDef]) -> type:
    """A Pydantic model with the field names of the real class *name*, its bases' included, and no types."""
    from pydantic import BaseModel, ConfigDict, create_model

    fields: dict[str, Any] = {}
    pending = [name]
    while pending:
        node = classes.get(pending.pop())
        if node is None:
            continue
        for item in node.body:
            if (
                isinstance(item, ast.AnnAssign)
                and isinstance(item.target, ast.Name)
                and item.target.id != "model_config"
            ):
                fields.setdefault(item.target.id, (Any, _plain_default(item.value)))
        pending.extend(base.id for base in reversed(node.bases) if isinstance(base, ast.Name))
    lenient = type("_Lenient", (BaseModel,), {"model_config": ConfigDict(protected_namespaces=())})
    return create_model(name, __base__=lenient, **fields)


def _schemas_are_real() -> bool:
    """True when ``models.schemas`` already exposes real Pydantic response models.

    Keyed on ``models.schemas`` (what the router decorates against) rather than
    the ``models`` parent — the parent may be a real hollow package installed by
    ``tests/services/conftest.py`` while ``models.schemas`` is still a MagicMock.
    """
    from pydantic import BaseModel

    schemas = sys.modules.get("models.schemas")
    if schemas is None or isinstance(schemas, MagicMock):
        return False
    sentinel = getattr(schemas, "CodeSyncStatusResponse", None)
    return isinstance(sentinel, type) and issubclass(sentinel, BaseModel)


def import_code_sync() -> types.ModuleType:
    """Import ``api.code_sync`` with real Pydantic schema stand-ins in place.

    Installs minimal ``BaseModel`` stand-ins for ``models.schemas`` only when the
    real models are absent (dev host / stubbed conftest), imports the router with
    them bound, then restores the pre-call ``models`` / ``models.schemas``
    entries so the stand-ins do not leak into later-collected directories.
    """
    if str(_BACKEND_ROOT) not in sys.path:
        sys.path.insert(0, str(_BACKEND_ROOT))

    # A cached api.code_sync is always good: a bad import (MagicMock response
    # models) raises FastAPIError and never caches.  Reuse the single instance
    # so every test_code_sync_* file — and any patch("api.code_sync.X") — targets
    # the SAME module object (distinct instances would make patches miss, #12572).
    cached = sys.modules.get("api.code_sync")
    if cached is not None:
        return cached

    if _schemas_are_real():
        return importlib.import_module("api.code_sync")

    snapshot = {key: sys.modules.get(key) for key in ("models", "models.schemas")}

    schemas = types.ModuleType("models.schemas")
    classes = _model_classes()
    for class_name in _schema_class_names():
        setattr(schemas, class_name, _stand_in(class_name, classes))

    models = sys.modules.get("models")
    if models is None or isinstance(models, MagicMock):
        models = types.ModuleType("models")
    models.schemas = schemas  # type: ignore[attr-defined]
    sys.modules["models"] = models
    sys.modules["models.schemas"] = schemas

    # Not cached (an earlier bad import would not have cached) — exec fresh with
    # the stand-ins bound, then restore the original models entries.
    try:
        module = importlib.import_module("api.code_sync")
    finally:
        for key, value in snapshot.items():
            if value is None:
                sys.modules.pop(key, None)
            else:
                sys.modules[key] = value
        restored = sys.modules.get("models")
        restored_schemas = sys.modules.get("models.schemas")
        if restored is not None and restored_schemas is not None and not isinstance(restored, MagicMock):
            restored.schemas = restored_schemas  # type: ignore[attr-defined]
        elif restored is models and restored_schemas is None:
            del models.schemas  # a real package must not keep the stand-in as its attribute

    return module


def bind_stand_ins(monkeypatch: "pytest.MonkeyPatch", module: types.ModuleType) -> None:
    """Give ``api.code_sync`` the stand-ins with fields for one test, whichever file imported it first (#14006)."""
    classes = _model_classes()
    for class_name in _schema_class_names():
        monkeypatch.setattr(module, class_name, _stand_in(class_name, classes))


def patch_real_deployed_root(monkeypatch: "pytest.MonkeyPatch", root: "Path | None" = None) -> None:
    """Swap the stubbed ``services.deployed_dir_resolver`` for the real module (#16236).

    ``api/code_sync.py`` imports ``get_live_dir``/``get_release_component_dir``
    from ``services.deployed_dir_resolver``, so the root conftest's AST-derived
    ``services.*`` stubbing (``autobot-slm-backend/conftest.py``) replaces the
    whole module with a ``MagicMock`` for every test collected here.
    ``_load_env_file``'s containment guard (``api/_pricing_post_sync.py``,
    #16229 review) reads its root through that same module's
    ``deployed_root()`` -- under the stub every call returns a MagicMock, so
    ``os.path.realpath(deployed_root())`` resolves to a nonsense path built
    from the mock's repr, and the guard rejects every real candidate no
    matter what ``SLM_DEPLOYED_ROOT`` is set to (setting the env var has
    nothing to act on: the stub never reads it).

    A test that needs the guard to run against a real root -- rather than
    always raising -- needs the genuine function in its place. Loads
    ``services/deployed_dir_resolver.py`` by file path (the same pattern the
    root conftest uses for the modules it must real-load, e.g. ``ssh_utils``)
    and binds it onto both ``sys.modules["services.deployed_dir_resolver"]``
    and the ``services`` stub's attribute (#9780 -- the two ways of reaching
    a submodule must converge on the same object), through ``monkeypatch`` so
    it reverts after the test and never leaks into another one. With *root*, it
    also points ``SLM_DEPLOYED_ROOT`` there, the pairing every guard-reaching
    test needs.
    """
    spec = importlib.util.spec_from_file_location("services.deployed_dir_resolver", _DEPLOYED_DIR_RESOLVER_SRC)
    real_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(real_module)  # type: ignore[union-attr]
    monkeypatch.setitem(sys.modules, "services.deployed_dir_resolver", real_module)
    services_stub = sys.modules.get("services")
    if services_stub is not None:
        monkeypatch.setattr(services_stub, "deployed_dir_resolver", real_module, raising=False)
    if root is not None:
        monkeypatch.setenv("SLM_DEPLOYED_ROOT", str(root))
