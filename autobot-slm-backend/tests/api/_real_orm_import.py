# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Shared real-sqlalchemy / real-schemas import helper for ``tests/api`` (#15640).

Third sibling of ``_code_sync_import.py`` and ``_health_import.py``, answering
the same problem those two answer: the root conftest stubs ``sqlalchemy``,
``models.database`` and ``models.schemas`` as ``MagicMock``s for import-time
safety, and ``api/services.py`` decorates its routes with
``response_model=ServiceListResponse`` (etc.) — FastAPI validates a response
model against a real Pydantic type at decoration time, so a bare import raises
``FastAPIError`` during collection.

Where those two install *fieldless* Pydantic stand-ins, this helper swaps the
REAL modules in for the duration of the import. Its callers need the genuine
article rather than a stand-in:

* ``test_restart_all_session_lifetime_15611.py`` asserts which objects cross a
  background boundary, and ``isinstance(item, Service)`` against a MagicMock is
  vacuously true for anything at all. It also drives a real in-memory engine.
* ``test_service_logs_timeout_vs_empty_15640.py`` asserts the *content* of the
  200 answer, and a fieldless stand-in silently drops the ``logs=""`` it is
  handed — which is precisely the empty-vs-incomplete ambiguity under test.

``sys.modules`` is restored after every swap, so the stubs stay in place for
every other test module (#11794 — ``tests/services`` real-loads
``services/auth.py``, whose ``from models.schemas import TokenResponse`` must
not see anything installed here).
"""

from __future__ import annotations

import contextlib
import functools
import importlib
import importlib.util
import sys
import types
from pathlib import Path
from unittest.mock import NonCallableMock

from autobot_shared.paths import project_root

SLM_ROOT = project_root() / "autobot-slm-backend"
if str(SLM_ROOT) not in sys.path:
    sys.path.insert(0, str(SLM_ROOT))

_SQLALCHEMY_MODULES = ("sqlalchemy", "sqlalchemy.ext", "sqlalchemy.ext.asyncio", "sqlalchemy.orm")


def _is_sqlalchemy_key(name: str) -> bool:
    return name == "sqlalchemy" or name.startswith("sqlalchemy.")


def load_real_module(name: str, path: Path):
    """Exec *path* under canonical *name* (registered so relative imports work)."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    sys.modules[name] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


# Real modules loaded after sqlalchemy, in dependency order, by default (what the routers' tests need).
DEFAULT_REAL_MODULES = ("models.database", "models.schemas", "models.fleet_schemas", "models.post_sync_action_run")


def build_real_modules(names: tuple[str, ...] = DEFAULT_REAL_MODULES) -> dict:
    """One-time real sqlalchemy + the named ``models``/``services`` modules snapshot.

    The root conftest stubs these as MagicMocks for import-time safety. The real
    packages are loaded once here and swapped in on demand, so a router is
    exercised against genuine ORM machinery rather than mock identity.

    ``names`` are loaded in order, each from the file its dotted name maps to under
    the SLM root. Each caller passes only what it needs (#22157: five copies of this
    function differed only in that list). Never repeat a name across calls to the one
    real ``Base``: two loads would declare the same table twice (#17455).
    """
    saved = {name: mod for name, mod in sys.modules.items() if _is_sqlalchemy_key(name)}
    saved.update({name: sys.modules.get(name) for name in names})
    for name in list(saved):
        sys.modules.pop(name, None)
    try:
        for name in _SQLALCHEMY_MODULES:
            importlib.import_module(name)
        importlib.import_module("sqlalchemy.dialects.sqlite")
        for name in names:  # models.fleet_schemas imports schemas (#18714)
            load_real_module(name, SLM_ROOT.joinpath(*name.split(".")).with_suffix(".py"))
        return {name: mod for name, mod in sys.modules.items() if _is_sqlalchemy_key(name)} | {
            name: sys.modules[name] for name in names
        }
    finally:
        for name in [n for n in sys.modules if _is_sqlalchemy_key(n)]:
            del sys.modules[name]
        for name in names:
            sys.modules.pop(name, None)
        for name, mod in saved.items():
            if mod is not None:
                sys.modules[name] = mod
            else:
                sys.modules.pop(name, None)


REAL_MODULES = build_real_modules()


@contextlib.contextmanager
def real_modules_swapped():
    """Temporarily put the real sqlalchemy/models modules into sys.modules."""
    saved = {name: sys.modules.get(name) for name in REAL_MODULES}
    sys.modules.update(REAL_MODULES)
    try:
        yield
    finally:
        for name, mod in saved.items():
            if mod is not None:
                sys.modules[name] = mod
            else:
                sys.modules.pop(name, None)


def import_modules_with_real_orm(import_names: tuple, path_loaded: dict | None = None) -> tuple:
    """Import *import_names* against the real ORM, restoring ``sys.modules`` after.

    ``path_loaded`` maps a dotted name to the file it must be exec'd from, for
    modules a normal import cannot reach: ``services`` is itself a MagicMock
    rather than a package, so ``services.service_restart`` has to be loaded by
    file spec and re-bound onto that stub. Those are loaded first, so a module
    in *import_names* that imports one of them binds the real object.

    Returns the loaded modules — ``path_loaded`` first, in declaration order,
    then *import_names* — as references the caller holds directly. Nothing is
    left behind in ``sys.modules``, so the stubs every other test module relies
    on are exactly as they were.
    """
    path_loaded = path_loaded or {}
    touched = tuple(path_loaded) + tuple(import_names)
    saved = {name: sys.modules.get(name) for name in touched}
    stub_built = _evict_stub_built_modules(exclude=touched)
    bindings = _parent_bindings(touched) + _parent_bindings(tuple(stub_built))
    before = set(sys.modules)
    try:
        with _stub_names_rebound(exclude=touched), real_modules_swapped():
            loaded = [load_real_module(name, path) for name, path in path_loaded.items()]
            for name in import_names:  # all evicted first: a name imported by an earlier one is bound once, not twice
                sys.modules.pop(name, None)
            for name in import_names:
                loaded.append(importlib.import_module(name))
            return tuple(loaded)
    finally:
        for name, mod in saved.items():
            if mod is not None:
                sys.modules[name] = mod
            else:
                sys.modules.pop(name, None)
        _drop_modules_first_imported_since(before)
        sys.modules.update(stub_built)
        _restore_parent_bindings(bindings)


_FIRST_PARTY_ROOTS = ("api", "models", "services")


def _mock_root(value):
    """The top of a mock's parent chain: ``stub.select().where`` -> ``stub``."""
    while getattr(value, "_mock_new_parent", None) is not None:
        value = value._mock_new_parent
    return value


def _evict_stub_built_modules(exclude: tuple) -> dict:
    """Pop, and return, every cached first-party module that was executed against the ORM stubs.

    The ORM stubs are whatever stands under a ``REAL_MODULES`` key right now -- the very objects
    ``real_modules_swapped`` replaces. A real module first imported while they stood in (by any
    earlier test module, at collection or at run time) holds their children as its globals --
    ``services.service_upsert``'s ``select`` (#19021). Left cached, the import below would bind it
    instead of building it against the real ORM, so the router under test runs ``select(...)`` on a
    mock. Popped here, it is rebuilt inside the swap; the caller puts the originals back afterwards,
    so whoever imported them keeps the object it holds. Only a mock descended from one of THOSE stubs
    counts: a module a caller built against its own mocks on purpose (``_real_auth_import``) is kept.
    """
    stubs = _orm_stub_ids()
    evicted = {}
    for name, mod in list(sys.modules.items()):
        if name in exclude or name in REAL_MODULES or name.split(".")[0] not in _FIRST_PARTY_ROOTS:
            continue
        if not isinstance(mod, types.ModuleType) or hasattr(mod, "__path__"):
            continue
        if any(isinstance(v, NonCallableMock) and id(_mock_root(v)) in stubs for v in vars(mod).values()):
            evicted[name] = sys.modules.pop(name)
    evicted.update(_evict_built_on_another_sqlalchemy(exclude, evicted))
    return evicted


_SHARED_ROOTS = ("autobot_shared", "user_management")


def _orm_stub_ids() -> set:
    """``id`` of each ORM stub: whatever mock stands under a ``REAL_MODULES`` key right now."""
    return {id(mod) for name in REAL_MODULES if isinstance(mod := sys.modules.get(name), NonCallableMock)}


@functools.lru_cache(maxsize=1)
def _real_sqlalchemy_exports() -> frozenset:
    """Every public name real ``sqlalchemy`` and ``sqlalchemy.orm`` (from ``REAL_MODULES``) export, computed once."""
    return frozenset(
        name
        for key in ("sqlalchemy", "sqlalchemy.orm")
        if key in REAL_MODULES
        for name in dir(REAL_MODULES[key])
        if not name.startswith("_")
    )


def _real_sqlalchemy_object(name: str):
    for key in ("sqlalchemy", "sqlalchemy.orm"):
        if key in REAL_MODULES and hasattr(REAL_MODULES[key], name):
            return getattr(REAL_MODULES[key], name)
    return _UNBOUND


def _stub_rooted_globals(mod, stubs: set, exports: frozenset) -> list:
    """Names *mod* binds to a mock descended from an ORM stub, under a name real sqlalchemy exports."""
    return [
        name
        for name, value in vars(mod).items()
        if name in exports and isinstance(value, NonCallableMock) and id(_mock_root(value)) in stubs
    ]


@contextlib.contextmanager
def _stub_names_rebound(exclude: tuple = ()):
    """Rebind, in place, the stub-rooted mocks cached shared-root modules hold under sqlalchemy export names.

    A mock's ``__module__`` is ``unittest.mock``, so the ``__module__`` check in ``_built_on_another_sqlalchemy``
    cannot see it. A shared-root module first imported while sqlalchemy was the conftest stub keeps a child of
    that stub (``func``, ``select``, ...) as its global and is stale for every importer rebuilt against the real
    ORM. Observed (#23310): ``sso_service`` imports the shared ``email_normalization`` under the stub, so it
    caches ``func`` as a mock; the rebuilt ``user_service``/``user_service_base`` bound it and
    ``test_slm_login_standalone_21153`` broke.

    Evicting and rebuilding such a module splits identity: a test that bound ``LastPlatformAdminError`` at
    collection (``last_platform_admin`` holds the stub's ``select``) sees a class the rebuilt route's ``except``
    no longer matches (#21018). So the module object is kept, and only the mock globals are rebound in its own
    ``__dict__`` to the real objects for the length of the swap; the originals go back on exit. Module and class
    identities never change. Pinned by ``real_orm_import_mock_binding_23310_test``.
    """
    stubs, exports = _orm_stub_ids(), _real_sqlalchemy_exports()
    originals = []
    try:
        for name, mod in list(sys.modules.items()):
            if name in exclude or name.split(".")[0] not in _SHARED_ROOTS:
                continue
            if not isinstance(mod, types.ModuleType) or hasattr(mod, "__path__"):
                continue
            for attr in _stub_rooted_globals(mod, stubs, exports):
                real = _real_sqlalchemy_object(attr)
                if real is not _UNBOUND:
                    originals.append((mod, attr, vars(mod)[attr]))
                    vars(mod)[attr] = real
        yield
    finally:
        for mod, attr, value in reversed(originals):
            vars(mod)[attr] = value


def _built_on_another_sqlalchemy(mod) -> bool:
    """Whether *mod* holds a sqlalchemy name that is not the one ``REAL_MODULES`` carries.

    A module first imported while another test module had its own private copy of sqlalchemy
    swapped in (``test_deactivated_user_token_20443``) keeps that copy's ``Column`` and ``Mapped``.
    Mixed with the copy used here, a model declares no primary key.
    """
    homes = [REAL_MODULES[n] for n in ("sqlalchemy", "sqlalchemy.orm") if n in REAL_MODULES]
    for value in vars(mod).values():
        if not str(getattr(value, "__module__", "")).startswith("sqlalchemy"):
            continue
        for home in homes:
            ours = getattr(home, getattr(value, "__name__", ""), value)
            if ours is not value:
                return True
    return False


def _derives_from(mod, names: set) -> bool:
    """Whether *mod* holds a name defined in, or a class subclassing a class defined in, one of *names*."""
    for value in vars(mod).values():
        if isinstance(value, types.ModuleType):
            if value.__name__ in names:
                return True
            continue
        mro = value.__mro__ if isinstance(value, type) else (value,)
        if any(getattr(k, "__module__", None) in names for k in mro):
            return True
    return False


def _evict_built_on_another_sqlalchemy(exclude: tuple, already: dict) -> dict:
    """Pop, and return, cached shared-model modules bound to a different sqlalchemy copy (see above).

    Taken to a fixed point: a module that only subclasses an evicted ``Base`` (``organization``) holds no
    sqlalchemy name itself, yet is bound to the same copy, and must be rebuilt with the rest.
    """
    candidates = {
        name: mod
        for name, mod in sys.modules.items()
        if name not in exclude
        and name not in already
        and name.split(".")[0] in _SHARED_ROOTS
        and isinstance(mod, types.ModuleType)
        and not hasattr(mod, "__path__")
    }
    evicted = {n: m for n, m in candidates.items() if _built_on_another_sqlalchemy(m)}
    grew = True
    while grew:
        grew = False
        for name, mod in candidates.items():
            if name not in evicted and _derives_from(mod, set(evicted)):
                evicted[name] = mod
                grew = True
    for name in evicted:
        sys.modules.pop(name, None)
    return evicted


def _drop_modules_first_imported_since(before: set) -> None:
    """Remove every module the swap imported that was not loaded beforehand, and its parent attribute.

    Loading e.g. ``services.post_sync_recorder`` transitively imports real submodules
    (``models.post_sync_schemas``, ``services.post_sync_*``...). Left in ``sys.modules`` they
    give a later stub-installing test an inconsistent ``models`` package (#17455: it broke
    test_colocated_managed_update_11605 at collection). Callers keep their returned references.
    """
    for name in [n for n in sys.modules if n not in before]:
        mod = sys.modules.pop(name)
        parent_name, _, attr = name.rpartition(".")
        parent = sys.modules.get(parent_name) if parent_name else None
        if parent is not None and getattr(parent, "__dict__", {}).get(attr) is mod:
            delattr(parent, attr)


_UNBOUND = object()


def _parent_bindings(names: tuple) -> list:
    """``(parent, attr, value)`` for each dotted name whose parent package is loaded.

    Importing ``api.roles`` also sets ``api.roles`` as an ATTRIBUTE of the ``api``
    package. Restoring ``sys.modules`` alone leaves that attribute on the real-ORM
    module, so a later ``patch("api.roles.x")`` patches one object while the code
    under test reads another (#18186: it broke test_colocated_managed_update_11605).
    """
    out = []
    for name in names:
        parent_name, _, attr = name.rpartition(".")
        parent = sys.modules.get(parent_name) if parent_name else None
        if parent is not None:
            out.append((parent, attr, getattr(parent, attr, _UNBOUND)))
    return out


def _restore_parent_bindings(bindings: list) -> None:
    for parent, attr, value in bindings:
        if value is _UNBOUND:
            if attr in vars(parent):
                delattr(parent, attr)
        else:
            setattr(parent, attr, value)
