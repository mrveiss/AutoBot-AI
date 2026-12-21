# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The shared base_service is the single implementation (#12647).

`user_management` is forked across both backends with 25 shared-but-divergent
files. `base_service` was byte-identical in both, which made it the safe first
move: nothing to reconcile.

These pin the property that matters — both backends resolve to the SAME class
objects, not merely equivalent ones. Two same-named classes are not
interchangeable (the trap #12913 fixed for CircuitState), so identity is the
assertion, not behaviour.
"""

import ast
import importlib.util
import pathlib
import sys

import pytest

from autobot_shared.testfile_names import is_test_filename
from autobot_shared.user_management.base_service import BaseService, TenantContext

_ROOT = pathlib.Path(__file__).resolve().parents[2]
_SHIMS = {
    "backend": _ROOT / "autobot-backend/user_management/services/base_service.py",
    "slm": _ROOT / "autobot-slm-backend/user_management/services/base_service.py",
}


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("backend", sorted(_SHIMS))
def test_shim_exists(backend):
    assert _SHIMS[backend].is_file(), f"{backend} shim missing"


@pytest.mark.parametrize("backend", sorted(_SHIMS))
def test_shim_resolves_to_the_shared_class(backend):
    """Same object, not a same-named twin — see #12913."""
    module = _load(_SHIMS[backend], f"shim_{backend}")

    assert module.BaseService is BaseService
    assert module.TenantContext is TenantContext


def test_both_backends_share_one_implementation():
    a = _load(_SHIMS["backend"], "shim_a")
    b = _load(_SHIMS["slm"], "shim_b")

    assert a.BaseService is b.BaseService


def test_package_reexports_the_public_surface():
    import autobot_shared.user_management as pkg

    assert pkg.BaseService is BaseService
    assert pkg.TenantContext is TenantContext


# --- De-fork guard (#22559, #12647): no service module may fork a shared one ---

_REPO = pathlib.Path(__file__).resolve().parents[2]
_SHARED = _REPO / "autobot_shared" / "user_management"
_SERVICES = ("autobot-backend", "autobot-slm-backend")
# Instrument floor: the backend has 18 modules with a shared counterpart and the SLM 17
# (#22559 added config.py and database.py to both). The floor only catches an empty or missing scan (a guard that passes
# vacuously). A deliberate consolidation that deletes a service module with a shared
# counterpart is a legitimate de-fork step (#22559) and lowers this floor in the same PR.
_MIN_SCANNED_PER_SERVICE = 17


def _shared_counterpart(rel: pathlib.Path) -> pathlib.Path:
    """Service ``services/x.py`` maps to shared ``x.py``; other paths map 1:1."""
    if rel.parts[0] == "services":
        return _SHARED / rel.name
    return _SHARED / rel


def _top_level_classes(tree: ast.Module) -> dict:
    return {n.name: n for n in tree.body if isinstance(n, ast.ClassDef)}


_SHARED_PKG = "autobot_shared.user_management"


def _import_origins(tree: ast.Module) -> dict:
    """Map each locally bound name to the dotted path it was imported from."""
    origins = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom):
            mod = "." * n.level + (n.module or "")
            origins.update({(a.asname or a.name): f"{mod}.{a.name}" for a in n.names})
        elif isinstance(n, ast.Import):
            for a in n.names:
                origins[a.asname or a.name.split(".")[0]] = a.name if a.asname else a.name.split(".")[0]
    return origins


def _dotted_origin(base: ast.expr, origins: dict):
    """Fully qualified dotted path of a base expression, or None if it is not an imported name."""
    if isinstance(base, ast.Name):
        return origins.get(base.id)
    if isinstance(base, ast.Attribute):
        head = _dotted_origin(base.value, origins)
        return f"{head}.{base.attr}" if head else None
    return None


def _is_shared_subclass(node: ast.ClassDef, shared_name: str, origins: dict) -> bool:
    """True when a base resolves to ``autobot_shared.user_management[.sub].<shared_name>``."""
    for b in node.bases:
        path = _dotted_origin(b, origins)
        if path and path.startswith(_SHARED_PKG + ".") and path.rsplit(".", 1)[1] == shared_name:
            return True
    return False


def fork_violations(rel: pathlib.Path, source: str, shared_source: str) -> list:
    """Return why ``source`` forks ``shared_source`` (empty when it does not).

    Only top-level classes are covered: nested classes and classes defined inside
    functions or conditionals are not compared.
    """
    if source == shared_source:
        return [f"{rel}: byte-identical to its shared module"]
    tree = ast.parse(source)
    origins = _import_origins(tree)
    mine = _top_level_classes(tree)
    theirs = _top_level_classes(ast.parse(shared_source))
    return [
        f"{rel}: redefines shared class {name} without subclassing it"
        for name, node in mine.items()
        if name in theirs and not _is_shared_subclass(node, name, origins)
    ]


def _services_with_counterpart(svc: str) -> list:
    """Service modules under ``svc`` that have a shared counterpart to compare."""
    root = _REPO / svc / "user_management"
    return [
        p
        for p in sorted(root.rglob("*.py"))
        if p.name not in ("__init__.py", "conftest.py")
        and not is_test_filename(p.name, include_js=False)
        and _shared_counterpart(p.relative_to(root)).is_file()
    ]


def _service_fork_violations() -> list:
    found = []
    for svc in _SERVICES:
        root = _REPO / svc / "user_management"
        for path in _services_with_counterpart(svc):
            rel = path.relative_to(root)
            shared = _shared_counterpart(rel).read_text(encoding="utf-8")
            found += [f"{svc}/{v}" for v in fork_violations(rel, path.read_text(encoding="utf-8"), shared)]
    return found


@pytest.mark.parametrize("svc", _SERVICES)
def test_fork_guard_scan_is_not_vacuous(svc):
    """A missing or empty user_management dir would make rglob scan nothing and pass."""
    seen = len(_services_with_counterpart(svc))
    assert seen >= _MIN_SCANNED_PER_SERVICE, f"{svc}: scanned {seen}, floor {_MIN_SCANNED_PER_SERVICE}"


def test_service_user_management_does_not_fork_shared_modules():
    assert _service_fork_violations() == []


def test_fork_guard_flags_known_bad_copy_and_redefinition():
    rel = pathlib.Path("services/x.py")
    shared = "class Foo:\n    pass\n"
    assert fork_violations(rel, shared, shared)
    assert fork_violations(rel, "class Foo:\n    y = 1\n", shared)
    ok = "from autobot_shared.user_management import x as shared_x\n\nclass Foo(shared_x.Foo):\n    y = 1\n"
    assert fork_violations(rel, ok, shared) == []
    aliased = "from autobot_shared.user_management.x import Foo as SharedFoo\n\nclass Foo(SharedFoo):\n    y = 1\n"
    assert fork_violations(rel, aliased, shared) == []


def test_fork_guard_rejects_lookalike_bases():
    """A base merely containing 'shared' or the name as a substring is not the shared class."""
    rel = pathlib.Path("services/x.py")
    shared = "class User:\n    pass\n"
    other = "import autobot_shared.other\n\nclass User(autobot_shared.other.Bar):\n    pass\n"
    assert fork_violations(rel, other, shared)
    core = "class User(UserCore):\n    pass\n"
    assert fork_violations(rel, core, shared)


def test_fork_guard_rejects_same_name_base_from_another_module():
    """Matching the final identifier is not enough: the base must come from the shared package."""
    rel = pathlib.Path("services/x.py")
    shared = "class User:\n    pass\n"
    attr = "from other_pkg import other_module\n\nclass User(other_module.User):\n    pass\n"
    assert fork_violations(rel, attr, shared)
    aliased = "from other_pkg.x import User as U\n\nclass User(U):\n    pass\n"
    assert fork_violations(rel, aliased, shared)
    plain = "import autobot_shared.user_management.x\n\nclass User(autobot_shared.user_management.x.User):\n    pass\n"
    assert fork_violations(rel, plain, shared) == []
