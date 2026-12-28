# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Free functions that stub or real-load one module name, split from :mod:`testkit.module_stubs` (#23287).

Nothing here depends on :class:`~testkit.module_stubs.StubSet`; ``module_stubs`` re-exports every
public name so ``from testkit.module_stubs import real_load_and_bind`` keeps working.
"""

from __future__ import annotations

import importlib
import importlib.util
import sys
import types
from enum import Enum
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock


def mark_catch_all(
    mod: types.ModuleType, getattr_fn: Any, real_dir: Path | None = None, delegate: types.ModuleType | None = None
) -> None:
    """Give *mod* a catch-all ``__getattr__`` and the marker the #23531 vacuity guard reads.

    ``__stub_real_dir__`` (None, or the str of the real package dir) lets ``testkit/stub_table.py`` decide
    statically, without importing anything, whether ``from <mod> import S`` binds a real submodule or the mock.
    A *delegate* is the real module the catch-all answers from FIRST (the redis_client stand-in): its public
    names are real, only names it lacks fall through to the mock. Every catch-all stub is marked through here.
    """
    mod.__getattr__ = getattr_fn  # type: ignore[attr-defined]
    mod.__stub_real_dir__ = None if real_dir is None else str(real_dir)  # type: ignore[attr-defined]
    mod.__stub_delegate__ = delegate  # type: ignore[attr-defined]


def make_pkg_stub(name: str, real_dir: Path | None = None) -> types.ModuleType:
    """Create a minimal package stub that Python's import machinery accepts.

    A bare MagicMock() cannot serve as a package because the importer
    requires ``__path__`` to be set for submodule resolution (e.g. when the
    code does ``from sqlalchemy.dialects.postgresql import ARRAY``).  We
    create a real ModuleType with ``__path__ = []`` so the dotted import chain
    succeeds while leaving every attribute access as a MagicMock via
    ``__getattr__``.

    With *real_dir* the stub fronts a real package directory: ``__path__`` points
    at it and an attribute naming a real submodule there (``from models import
    settings``) imports that module instead of answering with the mock, so the
    result does not depend on whether the real package happened to be imported
    before the stub was installed (#17850).

    The catch-all answers names with two underscores as well: ``__version__`` or ``__spec__`` of a stub is a
    mock, never missing. ``__file__`` is the one exception (#13234). A stub has no file, so
    ``getattr(mod, "__file__", None) is None`` tells a stub from a real module. With a mock there, that check
    called every stub real, and 68 tests ran against mocks unnoticed (#13233).
    """
    mod = types.ModuleType(name)
    mod.__path__ = [] if real_dir is None else [str(real_dir)]  # marks this as a package to the import system
    mod.__package__ = name
    mock_attr = MagicMock()

    def _getattr(attr: str) -> MagicMock:  # noqa: ANN001
        if attr == "__file__":
            raise AttributeError(f"{name} is a test stub and has no __file__")
        if real_dir is not None and not attr.startswith("__") and (real_dir / f"{attr}.py").is_file():
            return importlib.import_module(f"{name}.{attr}")
        return mock_attr

    mark_catch_all(mod, _getattr, real_dir)
    mod.pytest_plugins = []  # prevent MagicMock __getattr__ leaking into pytest plugin scan
    # Prevent _get_first_non_fixture_func from picking up MagicMock as setup/teardown hooks
    mod.setUpModule = None  # type: ignore[attr-defined]
    mod.setup_module = None  # type: ignore[attr-defined]
    mod.tearDownModule = None  # type: ignore[attr-defined]
    mod.teardown_module = None  # type: ignore[attr-defined]
    sys.modules[name] = mod
    return mod


class RealLoadError(ImportError):
    """A module with a real source file failed to execute; naming it beats a MagicMock stand-in (#23065)."""


# The ONLY third-party packages whose absence may degrade a real-load to a package stub (#23065).
# Anything else that fails is a defect in the module or its environment and must surface by name.
OPTIONAL_REAL_LOAD_DEPENDENCIES: frozenset[str] = frozenset()


def _is_optional_dependency_gap(exc: BaseException) -> bool:
    """True when *exc* is an ImportError for an allowlisted optional top-level package."""
    missing = getattr(exc, "name", None) if isinstance(exc, ImportError) else None
    return bool(missing) and missing.partition(".")[0] in OPTIONAL_REAL_LOAD_DEPENDENCIES


def _stub_or_fail(name: str, path: Path, exc: Exception, previous: Any) -> None:
    """Stub *name* for a missing file or allowlisted optional dependency; otherwise raise naming both (#23065)."""
    if not path.is_file() or _is_optional_dependency_gap(exc):
        sys.modules[name] = make_pkg_stub(name)
        return
    if previous is None:
        sys.modules.pop(name, None)
    else:
        sys.modules[name] = previous
    raise RealLoadError(f"real-load of {name!r} from {path} failed: {type(exc).__name__}: {exc}") from exc


def real_load_and_bind(name: str, path: Path) -> None:
    """Real-load module *name* from *path*, overwriting any stub, and ALWAYS
    bind it as an attribute on its parent package module (#11661 — merged
    ``_load_real_mod`` + ``_real_load_service``).

    The parent bind is load-bearing (#11532/#11618): ``unittest.mock.patch``
    resolves ``"pkg.mod.NAME"`` via ``getattr(sys.modules["pkg"], "mod")``.
    When ``pkg`` is a MagicMock package stub, its catch-all ``__getattr__``
    returns a mock singleton, so without the setattr patch() silently patches
    the wrong object while the real module's globals stay untouched (inert
    patch).  Falls back to a package stub only when the file does not exist or
    an allowlisted optional dependency is missing; any other failure raises
    :class:`RealLoadError` naming the module (#23065).
    """
    # #12839: never re-execute a module that is ALREADY real-loaded from this
    # same file. Re-executing builds a second set of class objects and swaps
    # them into sys.modules, while every module that imported the first set
    # keeps referencing it — so `isinstance(x, Cls)` fails against an object
    # whose repr says it IS a Cls. That is what broke test_claim_classifier:
    # services.claim_classifier imported .knowledge_grounding_models at
    # collection, then _real_load_light_services re-executed the same file.
    # Re-execution is only needed to replace a *stub*, so an already-real module
    # is left alone and only the parent bind below is (re)applied.
    _existing = sys.modules.get(name)
    if _existing is not None and getattr(_existing, "__file__", None) == str(path):
        parent, _, child = name.rpartition(".")
        if parent and parent in sys.modules:
            setattr(sys.modules[parent], child, _existing)
        return

    spec = importlib.util.spec_from_file_location(name, str(path))
    if not spec or not spec.loader:
        return
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    try:
        spec.loader.exec_module(mod)
    except Exception as exc:
        _stub_or_fail(name, path, exc, _existing)
        return
    parent, _, child = name.rpartition(".")
    if parent and parent in sys.modules:
        setattr(sys.modules[parent], child, mod)


def install_error_boundaries_stub() -> None:
    """Install a minimal ``autobot_shared.error_boundaries`` unless one is already loaded (#22157).

    Moved unchanged from ``api/batch_jobs_schedules_test.py`` and
    ``tests/test_health_probe_data_contract.py``, which each carried a copy.
    """
    if "autobot_shared.error_boundaries" in sys.modules:
        return

    class _ErrorCategory(Enum):
        # #14881: CLIENT_ERROR removed -- production's ErrorCategory
        # (utils/error_boundaries/types.py) has 18 members and that is not one
        # of them; nothing referenced it. A minimal stub is fine, an invented
        # member is not.
        SERVER_ERROR = "server_error"

    _eb = types.ModuleType("autobot_shared.error_boundaries")
    _eb.__package__ = "autobot_shared"
    _eb.ErrorCategory = _ErrorCategory  # type: ignore[attr-defined]
    _eb.with_error_handling = lambda *a, **k: (lambda f: f)  # type: ignore[attr-defined]
    sys.modules["autobot_shared.error_boundaries"] = _eb
