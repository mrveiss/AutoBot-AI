# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One way to stub a package in ``sys.modules``, instead of sixteen (#13451).

Seven conftests and nine test modules each hand-roll this, and the differences
between them are where the bugs live. Every rule below was learned from a
defect during the #13162 campaign, not chosen on taste:

1. **Hollow package, real ``__path__``.** Point ``__path__`` at the real
   directory so every genuine submodule stays importable; only the parent
   ``__init__.py`` is bypassed. An empty ``__path__`` also blocked
   ``agents.agent_client``, which broke *collection* of files gathered later in
   the same worker (#13383, #13385).

2. **Never displace an already-imported real module.** A helper that returns
   whatever is already in ``sys.modules`` let a test assign over
   ``autobot_shared.async_compat.run_or_schedule`` and break it process-wide
   (#13385). :func:`install` refuses any target that has ``__file__``.

3. **Bind on the parent package.** ``unittest.mock.patch("pkg.mod.NAME")``
   resolves via ``getattr(sys.modules["pkg"], "mod")``, not a ``sys.modules``
   lookup, so a submodule injected without the attribute makes every patch
   against it silently inert (#11532, #12463).

4. **Restore children, not just the parent.** Popping a package while its
   children remain leaves a re-imported real package without its attributes
   (#13386).

5. **Timing: unload after import, reinstall around the tests.** The stubs are
   needed while the module imports its subject, and again while its own tests
   run — but *not in between*, and "in between" is when pytest imports every
   other module in the session. A teardown fixture is too late: the leak guard
   reports at the **import** of the next file, before any fixture has run
   (#13435, #13459).

Usage from a conftest::

    from testkit.module_stubs import StubSet

    stubs = StubSet()
    stubs.install_package("agent_loop", BACKEND / "agent_loop")
    stubs.real_load("agent_loop.search.base", BACKEND / "agent_loop/search/base.py")
    stubs.detach()                      # nothing left in sys.modules

    reinstall_around_tests = stubs.fixture(scope="package")

``autobot-backend`` is on ``pytest.ini``'s ``pythonpath``, so this import works
from a conftest even under ``--import-mode=importlib`` — which does *not* put a
test's own directory on ``sys.path``, and is why a helper placed beside the
tests would not be importable (the trap #13368 records for ``tools/codemods``).
"""

from __future__ import annotations

import importlib.util
import sys
import types
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Tuple
from unittest.mock import MagicMock

import pytest

_MISSING = object()


def _is_real_module(module: Any) -> bool:
    """True only for a genuine, file-backed module — never for a stand-in.

    The check is ``isinstance(..., str)`` rather than a truthiness test because
    a module carrying a PEP-562 module-level ``__getattr__`` shim answers *every*
    attribute, dunders included, so ``getattr(module, "__file__", None)`` hands
    back a truthy ``MagicMock`` and a truthiness test reads the stand-in as a
    real module.

    Note this is specifically about module-level ``__getattr__``. A bare
    ``MagicMock`` is *not* the hazard: ``Mock.__getattr__`` rejects dunder names,
    so ``getattr(MagicMock(), "__file__", None)`` is ``None`` and would classify
    correctly either way. Only a genuine ``str`` path proves a real module.
    """
    return isinstance(getattr(module, "__file__", None), str)


def _package_attrs(root: str) -> dict:
    """``{module name: its attributes now}`` for *root* and every loaded module under it (a shallow snapshot)."""
    return {
        key: dict(vars(mod))
        for key, mod in list(sys.modules.items())
        if (key == root or key.startswith(root + ".")) and hasattr(mod, "__dict__")
    }


class StubSet:
    """A group of module stubs owned by one conftest, with an honest lifecycle."""

    def __init__(self) -> None:
        # name -> what was in sys.modules before we touched it (or _MISSING).
        self._displaced: Dict[str, Any] = {}
        # (parent_module, attribute, previous value or _MISSING)
        self._binds: List[Tuple[Any, str, Any]] = []
        self._owned: Dict[str, types.ModuleType] = {}
        self._detached: Dict[str, types.ModuleType] = {}
        # name -> (module we mutated, its previous __path__ or _MISSING)
        self._paths: List[Tuple[Any, Any]] = []
        # names evicted by :meth:`evict`; restored alongside the owned ones.
        self._evicted: List[str] = []

    # -- construction ----------------------------------------------------

    def adopt_package(self, name: str, path: Path) -> types.ModuleType:
        """Give the session's EXISTING package a real ``__path__``, without replacing it.

        Use this, not :meth:`install_package`, whenever something earlier in the
        session already planted the package and other modules may hold references
        to that object.

        The difference is the whole of #13551. ``install_package`` builds a fresh
        ``ModuleType`` and puts it in ``sys.modules``. If a root conftest already
        planted ``agent_loop`` and ``agent_loop/tests/`` has since bound
        ``AgentLoop`` from it, replacing the package object splits identity: the
        bindings survive, but ``sys.modules`` no longer holds the module that owns
        them, so ``patch("agent_loop.loop.X")`` re-imports a SECOND copy from disk
        and patches that one. The real module's globals stay untouched — an inert
        patch, with production code running unmocked while the test asserts against
        a mock nothing calls.

        Rule 2 does not apply here: we are not displacing anything. A genuinely
        file-backed package is adopted as readily as a synthetic one, since all we
        change is ``__path__``, and that change is recorded and restored.
        """
        existing = sys.modules.get(name)
        if existing is None:
            return self.install_package(name, path)

        self._paths.append((existing, getattr(existing, "__path__", _MISSING)))
        existing.__path__ = [str(path)]  # type: ignore[attr-defined]
        self._bind_on_parent(name, existing)
        return existing

    def install_package(self, name: str, path: Path) -> types.ModuleType:
        """Register *name* as a hollow package whose ``__path__`` is the real dir.

        Refuses to displace a real, file-backed module (rule 2). Always returns
        *our* module for *name*, never whatever happens to occupy the slot: a
        caller decorates the return value, and handing back a foreign module
        means those attributes land somewhere nothing will ever read.

        Re-installing a name we already own reuses the same module object rather
        than building a second one. A second object would be silently discarded
        by :meth:`reattach`, which restores from ``_detached`` — so anything the
        caller patched onto it would be invisible for the whole run.
        """
        self._refuse_if_real(name)

        module = self._owned.get(name)
        if module is None:
            module = types.ModuleType(name)
            module.__path__ = [str(path)]  # type: ignore[attr-defined]
            module.__package__ = name
        return self._install(name, module)

    def owns(self, name: str) -> bool:
        return name in self._owned

    def put(self, name: str, module: types.ModuleType) -> types.ModuleType:
        """Install the caller-built *module* under *name* (refusing a real one), recording what it displaced."""
        self._refuse_if_real(name)
        return self._install(name, module)

    def _install(self, name: str, module: types.ModuleType) -> types.ModuleType:
        self._owned[name] = module
        self._displaced.setdefault(name, sys.modules.get(name, _MISSING))
        self._detached.pop(name, None)
        sys.modules[name] = module
        self._bind_on_parent(name, module)
        return module

    def _refuse_if_real(self, name: str) -> None:
        """Rule 2, enforced at every point that writes ``sys.modules``."""
        existing = sys.modules.get(name)
        if existing is not None and _is_real_module(existing):
            raise RuntimeError(
                f"refusing to stub {name!r}: a real module is already imported from "
                f"{existing.__file__}. Stubbing it would replace it for the whole "
                f"process, which is how #13385 broke autobot_shared.async_compat."
            )

    def real_load(self, name: str, file_path: Path, reuse_if_loaded: bool = True) -> Optional[types.ModuleType]:
        """Execute a real source file and register it under *name*.

        Preferred over a mock whenever downstream code imports concrete names
        from the module — a hand-written stand-in silently lacks them (#13385).

        With *reuse_if_loaded* (the default), a module already loaded from this
        very file is left alone and only re-bound on its parent. Re-executing it
        would build a second set of class objects while every existing importer
        keeps referencing the first — the same identity split :meth:`adopt_package`
        exists to avoid, one level down. Pass ``False`` only when you genuinely
        want a fresh execution and know nothing holds a reference.
        """
        if reuse_if_loaded:
            already = sys.modules.get(name)
            if already is not None and getattr(already, "__file__", None) == str(file_path):
                self._bind_on_parent(name, already)
                return already

        self._refuse_if_real(name)
        spec = importlib.util.spec_from_file_location(name, str(file_path))
        if not spec or not spec.loader:
            # Returning None here would leave any placeholder in place and surface
            # later as a confusing "new sys.modules leak" rather than as the file
            # being missing, which is what actually went wrong.
            raise RuntimeError(f"cannot build an import spec for {name!r} from {file_path}")
        module = importlib.util.module_from_spec(spec)
        # No `or name` fallback: a top-level module's __package__ is "", and
        # naming itself would let a relative import inside it resolve against
        # itself instead of raising.
        module.__package__ = name.rpartition(".")[0]
        self._displaced.setdefault(name, sys.modules.get(name, _MISSING))
        sys.modules[name] = module
        self._owned[name] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            # CPython removes a half-initialized module on import failure; a
            # helper that leaves one behind is strictly worse than a plain
            # import, and leaves the leak guard (#13361) blaming the importing
            # file for a key nobody owns.
            self._owned.pop(name, None)
            self._put_back(name)
            raise
        self._bind_on_parent(name, module)
        return module

    def install_module(self, name: str, module: types.ModuleType) -> types.ModuleType:
        """Register an already-built *module* as *name*, recorded so :meth:`restore` takes it back out.

        For a module that is not loaded from a file (a placeholder that raises on use); same rules as
        :meth:`real_load`: a real, file-backed module is never displaced, and the parent gets the attribute.
        """
        self._refuse_if_real(name)
        self._displaced.setdefault(name, sys.modules.get(name, _MISSING))
        sys.modules[name] = module
        self._owned[name] = module
        self._bind_on_parent(name, module)
        return module

    def evict(self, name: str, descendants: bool = True, only_stubs: bool = False) -> None:
        """Remove *name* (and by default everything under it) from ``sys.modules``.

        For a conftest that must let the normal import machinery load a real
        package over a stub left by an ancestor conftest. What is removed is
        recorded, together with the parent's attribute for it, so :meth:`restore`
        puts the stub back exactly as it was (#13596). A bare ``del`` here is how
        the previous hand-rolled copies came to restore nothing.

        With *only_stubs*, genuine file-backed modules are left in place (rule 2):
        evicting one and re-importing it mints a second copy while every earlier
        importer keeps the first, and the leak guard reports the swapped key.
        """
        prefix = name + "."
        for key in [k for k in sys.modules if k == name or (descendants and k.startswith(prefix))]:
            if only_stubs and _is_real_module(sys.modules[key]):
                continue
            parent_name, _, leaf = key.rpartition(".")
            parent = sys.modules.get(parent_name) if parent_name else None
            if parent is not None:
                self._binds.append((parent, leaf, getattr(parent, leaf, _MISSING)))
            self._displaced.setdefault(key, sys.modules[key])
            self._evicted.append(key)
            del sys.modules[key]

    def import_real(self, name: str) -> types.ModuleType:
        """Import *name* through the normal machinery and own the keys it adds.

        Pair with :meth:`evict`. Only newly added keys inside *name*'s top-level
        package become owned: transitive third-party imports are real modules
        nobody stubbed and are left alone.
        """
        root = name.partition(".")[0]
        snap = self.snapshot([root])
        module = importlib.import_module(name)
        self.own_imported_since(snap, lambda key, _mod: key == root or key.startswith(root + "."))
        return module

    @staticmethod
    def snapshot(roots: Iterable[str]) -> Tuple[set, dict]:
        """Loaded keys plus the attributes of every package under *roots*; input to :meth:`own_imported_since`."""
        return set(sys.modules), {k: v for root in set(roots) for k, v in _package_attrs(root).items()}

    def own_imported_since(self, snap: Tuple[set, dict], should_own: Callable[[str, Any], bool]) -> None:
        """Own each module added since *snap* for which ``should_own(key, module)`` holds, so restore drops it."""
        for key in [k for k in sys.modules if k not in snap[0] and should_own(k, sys.modules[k])]:
            self._displaced.setdefault(key, _MISSING)
            self._owned[key] = sys.modules[key]
            self._record_import_bind(key, *snap)

    def _record_import_bind(self, key: str, before: set, attrs_before: dict) -> None:
        """Remember the parent attribute the import machinery bound for a key we now own.

        Importing ``pkg.leaf`` sets ``pkg.leaf`` as an attribute of an already
        loaded ``pkg``. Popping the ``sys.modules`` key alone leaves that
        attribute pointing at the module, so a later ``from pkg import leaf``
        gets the stale copy. Only a parent that existed before the import needs
        this: a parent we also own is discarded whole.

        What the parent held under that name BEFORE the import (``attrs_before``)
        is what restore puts back, for every key the import added. A transitive
        ``import pkg.sibling`` rebinds ``pkg.sibling`` over a value it already held.
        """
        parent_name, _, leaf = key.rpartition(".")
        if parent_name in before:
            previous = attrs_before.get(parent_name, {}).get(leaf, _MISSING)
            self._binds.append((sys.modules[parent_name], leaf, previous))

    def _bind_on_parent(self, name: str, module: types.ModuleType) -> None:
        """Rule 3 — make ``getattr(parent, leaf)`` work, so patch() can resolve."""
        parent_name, _, leaf = name.rpartition(".")
        if not parent_name:
            return
        parent = sys.modules.get(parent_name)
        if parent is None:
            return
        self._binds.append((parent, leaf, getattr(parent, leaf, _MISSING)))
        setattr(parent, leaf, module)

    # -- lifecycle -------------------------------------------------------

    def detach(self) -> None:
        """Remove the stubs from ``sys.modules``, keeping them for reinstall.

        Call this once the importing is done. Between detach and the fixture,
        nothing of ours is visible — which is the window in which pytest imports
        the rest of the session (rule 5).
        """
        for name in reversed(list(self._owned)):
            current = sys.modules.get(name)
            if current is not None:
                self._detached[name] = current
            self._put_back(name)
        self._restore_binds()

    def reattach(self) -> None:
        """Put the detached stubs back, with their parent bindings.

        Install order, not detach order: ``_bind_on_parent`` looks the parent up
        in ``sys.modules``, so a child reattached first finds nothing to bind on
        and the attribute is silently never set — which surfaces later as
        ``AttributeError: module 'agent_loop' has no attribute 'search'``.
        ``detach`` walks in reverse for the same reason, mirrored.

        Rule 2 is enforced here too, and this is the point where it actually
        matters. ``install_package`` checks at conftest import, when nothing is
        imported yet; ``reattach`` runs *after* pytest has imported the whole
        session, so it is the call that can genuinely find a real module in the
        slot. Overwriting it here would then make ``restore`` pop the real
        module — rule 2 enforced only in the safe window is rule 2 not enforced.

        What we displace is recorded by plain assignment, not ``setdefault``, so
        ``restore`` undoes the *most recent* attach rather than a stale one.
        """
        if self._owned and not self._detached:
            raise RuntimeError(
                "reattach() before detach(): there is nothing to reinstall, but "
                "restore() will still uninstall at teardown, so the stubs would "
                "vanish permanently after the first scope. Call detach() once "
                "the importing is done (rule 5)."
            )
        for name in self._owned:
            module = self._detached.get(name)
            if module is None:
                continue
            self._refuse_if_real(name)
            current = sys.modules.get(name, _MISSING)
            self._displaced[name] = current
            sys.modules[name] = module
            self._bind_on_parent(name, module)

    def restore(self) -> None:
        """Return ``sys.modules`` to what it was before this StubSet existed.

        Clears the bookkeeping afterwards. Leaving ``_owned``/``_displaced``
        populated makes every later ``restore()`` re-pop the same keys, which is
        how a legitimately re-imported module gets destroyed by a teardown that
        should have been a no-op.
        """
        for name in reversed(list(self._owned)):
            self._put_back(name)
        for name in reversed(self._evicted):
            if name not in self._owned:
                self._put_back(name)
        self._restore_binds()
        self._restore_paths()
        self._evicted.clear()
        self._owned.clear()
        self._displaced.clear()
        self._detached.clear()

    def _put_back(self, name: str) -> None:
        """Restore one key to its pre-StubSet value, removing it only if it was absent.

        Deliberately not ``pop`` then re-add: the sys.modules leak guard (#13361)
        attributes any key that *appears* during a file's execution to that file,
        so briefly removing a key that already existed makes the file look like
        the one that installed it. Assigning the previous value straight back
        means a pre-existing key is never absent at any point.
        """
        previous = self._displaced.get(name, _MISSING)
        if previous is _MISSING:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = previous

    def real_load_package(self, name: str, init_path: Path, package_dir: Path) -> Optional[types.ModuleType]:
        """:meth:`real_load` an ``__init__.py``, keeping the package's ``__path__``.

        Executing an ``__init__.py`` through a *file* spec yields a module with no
        ``__path__``, so ``from pkg.sub import X`` stops resolving from disk for
        everything imported afterwards. Restoring it is not optional, and doing it
        by hand at each call site is how the three copies of this logic drifted.
        """
        module = self.real_load(name, init_path)
        if module is not None:
            module.__path__ = [str(package_dir)]  # type: ignore[attr-defined]
        return module

    def _restore_paths(self) -> None:
        """Undo ``__path__`` mutations made by :meth:`adopt_package`.

        The leak guard compares ``sys.modules`` *identity*, so it cannot see a
        mutated ``__path__`` — an unrestored one silently re-enables on-disk
        resolution of a whole package for every later-collected sibling.
        """
        for module, previous in reversed(self._paths):
            if previous is _MISSING:
                try:
                    delattr(module, "__path__")
                except AttributeError:
                    pass
            else:
                module.__path__ = previous
        self._paths.clear()

    def _restore_binds(self) -> None:
        for parent, attribute, previous in reversed(self._binds):
            if previous is _MISSING:
                if hasattr(parent, attribute):
                    try:
                        delattr(parent, attribute)
                    except AttributeError:
                        pass
            else:
                setattr(parent, attribute, previous)
        self._binds.clear()

    # -- pytest wiring ---------------------------------------------------

    def fixture(self, scope: str = "package"):
        """An autouse fixture that reinstalls these stubs around the tests.

        Pair with :meth:`detach` at conftest import time: the stubs exist while
        the module imports its subject, vanish while pytest collects everything
        else, and come back only for the tests that need them.

        Teardown is :meth:`detach`, not :meth:`restore` — the symmetric, repeatable
        counterpart of ``reattach``. ``restore`` is terminal: it clears the
        bookkeeping, so a second scope would find nothing to reinstall and the
        stubs would be gone for the rest of the run. That failure is silent,
        which is exactly the kind this helper exists to stop.
        """

        @pytest.fixture(scope=scope, autouse=True)
        def _reattach_stubs() -> Iterator[None]:
            self.reattach()
            yield
            self.detach()

        return _reattach_stubs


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
    """
    mod = types.ModuleType(name)
    mod.__path__ = [] if real_dir is None else [str(real_dir)]  # marks this as a package to the import system
    mod.__package__ = name
    mock_attr = MagicMock()

    def _getattr(attr: str) -> MagicMock:  # noqa: ANN001
        if real_dir is not None and not attr.startswith("__") and (real_dir / f"{attr}.py").is_file():
            return importlib.import_module(f"{name}.{attr}")
        return mock_attr

    mod.__getattr__ = _getattr  # type: ignore[attr-defined]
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
