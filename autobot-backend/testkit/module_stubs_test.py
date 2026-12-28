# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for testkit.module_stubs (#13451).

Each test pins one of the five rules the helper exists to enforce, and each rule
came from a defect during the #13162 campaign. The rule numbers match the
module docstring.

Run: python3 -m pytest autobot-backend/testkit/module_stubs_test.py
"""

from __future__ import annotations

import importlib
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from testkit import module_stub_loaders, module_stubs
from testkit.module_stubs import RealLoadError, StubSet, real_load_and_bind

_REAL_DIR = Path(__file__).resolve().parent


@pytest.fixture
def clean_modules():
    """Remove the scratch names before and after, so tests cannot leak into each other."""
    names = ["scratchpkg", "scratchpkg.child", "scratchpkg.leaf", "scratchpkg.sibling"]
    saved = {n: sys.modules[n] for n in names if n in sys.modules}
    for n in names:
        sys.modules.pop(n, None)
    yield names
    for n in names:
        sys.modules.pop(n, None)
    sys.modules.update(saved)


# ------------------------------------------------------- rule 1: real __path__


def test_installed_package_keeps_a_real_path(clean_modules):
    stubs = StubSet()
    module = stubs.install_package("scratchpkg", _REAL_DIR)
    assert module.__path__ == [str(_REAL_DIR)], "an empty __path__ blocks every real submodule (#13383)"
    stubs.restore()


def test_a_real_submodule_imports_through_the_hollow_package(clean_modules, tmp_path):
    """The point of rule 1, asserted on behaviour rather than on __path__.

    The package's own __init__.py is bypassed — here it raises, to prove it was
    never executed — while a genuine sibling submodule still imports (#13383).
    """
    (tmp_path / "__init__.py").write_text("raise AssertionError('__init__ must be bypassed')\n", encoding="utf-8")
    (tmp_path / "leaf.py").write_text("VALUE = 'imported through the stub'\n", encoding="utf-8")

    stubs = StubSet()
    stubs.install_package("scratchpkg", tmp_path)
    leaf = importlib.import_module("scratchpkg.leaf")

    assert leaf.VALUE == "imported through the stub"
    stubs.restore()


# --------------------------------------- rule 2: never displace a real module


def test_refuses_to_displace_a_real_module():
    stubs = StubSet()
    with pytest.raises(RuntimeError, match="refusing to stub"):
        stubs.install_package("json", _REAL_DIR)


def test_a_module_level_getattr_shim_is_not_mistaken_for_a_real_module(clean_modules):
    """A PEP-562 module-level __getattr__ answers dunders too, so __file__ comes
    back a truthy MagicMock and a truthiness test would read the shim as real.

    A bare MagicMock is deliberately NOT the case under test: Mock.__getattr__
    rejects dunder names, so its __file__ is None and either check classifies it
    correctly. Only the module-level shim distinguishes the two.
    """
    placeholder = types.ModuleType("scratchpkg")
    placeholder.__getattr__ = lambda _name: MagicMock()  # type: ignore[attr-defined]
    assert getattr(placeholder, "__file__", None), "premise: the shim answers __file__ truthily"
    assert getattr(MagicMock(), "__file__", None) is None, "premise: a bare mock does not"
    sys.modules["scratchpkg"] = placeholder

    stubs = StubSet()
    stubs.install_package("scratchpkg", _REAL_DIR)  # must not raise
    assert sys.modules["scratchpkg"] is not placeholder
    stubs.restore()
    assert sys.modules["scratchpkg"] is placeholder


def test_a_package_stub_has_no_file_so_the_obvious_check_tells_it_from_a_real_module(clean_modules):
    """#13234: a mock ``__file__`` made ``getattr(mod, "__file__", None) is None`` call every stub real."""
    stub = module_stubs.make_pkg_stub("scratchpkg")
    assert getattr(stub, "__file__", None) is None and not hasattr(stub, "__file__")
    assert getattr(module_stubs, "__file__", None) is not None, "the contrast: a real module has one"
    assert isinstance(stub.anything, MagicMock) and isinstance(stub.__version__, MagicMock)


def test_reattach_refuses_to_displace_a_module_imported_while_detached(clean_modules, tmp_path):
    """Rule 2 enforced only in the safe window is rule 2 not enforced.

    install_package checks at conftest import, when nothing is imported yet.
    reattach runs after pytest has imported the whole session — it is the call
    that can actually find a real module in the slot, and overwriting it there
    would make restore() pop the real module for the rest of the process.
    """
    stubs = StubSet()
    stubs.install_package("scratchpkg", _REAL_DIR)
    stubs.detach()

    real = tmp_path / "scratchpkg.py"
    real.write_text("VALUE = 'the real one'\n", encoding="utf-8")
    spec = importlib.util.spec_from_file_location("scratchpkg", str(real))
    genuine = importlib.util.module_from_spec(spec)
    sys.modules["scratchpkg"] = genuine
    spec.loader.exec_module(genuine)

    with pytest.raises(RuntimeError, match="refusing to stub"):
        stubs.reattach()
    assert sys.modules["scratchpkg"] is genuine, "the real module must survive"


def test_reattach_without_detach_is_refused(clean_modules):
    """A no-op reattach paired with a real teardown makes the stubs vanish after
    the first scope, silently. Better to say so than to half-work."""
    stubs = StubSet()
    stubs.install_package("scratchpkg", _REAL_DIR)
    with pytest.raises(RuntimeError, match="before detach"):
        stubs.reattach()
    stubs.restore()


def test_reinstall_after_detach_reuses_the_same_object(clean_modules):
    """reattach restores from _detached, so a second object built for the same
    name is silently discarded and anything patched onto it is never seen."""
    stubs = StubSet()
    first = stubs.install_package("scratchpkg", _REAL_DIR)
    stubs.detach()
    second = stubs.install_package("scratchpkg", _REAL_DIR)
    assert second is first
    second.marker = "patched by the caller"  # type: ignore[attr-defined]

    stubs.detach()
    stubs.reattach()
    assert getattr(sys.modules["scratchpkg"], "marker", None) == "patched by the caller"
    stubs.restore()


def test_real_load_leaves_nothing_behind_when_the_module_raises(clean_modules, tmp_path):
    """CPython removes a half-initialized module on import failure. A helper that
    leaves one behind is strictly worse than a plain import, and hands the leak
    guard a key nobody owns."""
    source = tmp_path / "boom.py"
    source.write_text("raise ValueError('boom')\n", encoding="utf-8")

    stubs = StubSet()
    stubs.install_package("scratchpkg", tmp_path)
    with pytest.raises(ValueError, match="boom"):
        stubs.real_load("scratchpkg.leaf", source)
    assert "scratchpkg.leaf" not in sys.modules
    stubs.restore()


# ----------------------------------------------- rule 3: bind on the parent


def test_child_is_bound_as_an_attribute_of_its_parent(clean_modules):
    """patch("pkg.mod.NAME") resolves via getattr, not a sys.modules lookup."""
    stubs = StubSet()
    parent = stubs.install_package("scratchpkg", _REAL_DIR)
    stubs.install_package("scratchpkg.child", _REAL_DIR)
    assert getattr(parent, "child", None) is sys.modules["scratchpkg.child"]
    stubs.restore()


def test_install_module_refuses_to_displace_a_real_module():
    stubs = StubSet()
    with pytest.raises(RuntimeError, match="refusing to stub"):
        stubs.install_module("json", types.ModuleType("json"))


def test_install_module_registers_the_module_and_binds_it_on_the_parent(clean_modules):
    stubs = StubSet()
    parent = stubs.install_package("scratchpkg", _REAL_DIR)
    placeholder = types.ModuleType("scratchpkg.child")

    assert stubs.install_module("scratchpkg.child", placeholder) is placeholder
    assert sys.modules["scratchpkg.child"] is placeholder
    assert parent.child is placeholder, "patch('pkg.child.X') resolves through getattr on the parent"
    stubs.restore()


def test_restore_removes_an_installed_module_and_unbinds_the_parent_attribute(clean_modules):
    stubs = StubSet()
    parent = stubs.install_package("scratchpkg", _REAL_DIR)
    stubs.install_module("scratchpkg.child", types.ModuleType("scratchpkg.child"))

    stubs.restore()

    assert "scratchpkg.child" not in sys.modules
    assert not hasattr(parent, "child"), "a parent attribute the stub added must not outlive it"


def test_restore_puts_back_the_value_an_installed_module_displaced(clean_modules):
    earlier = types.ModuleType("scratchpkg.child")  # a stub (no __file__), so it is not refused as a real module
    sys.modules["scratchpkg.child"] = earlier
    stubs = StubSet()

    stubs.install_module("scratchpkg.child", types.ModuleType("scratchpkg.child"))
    assert sys.modules["scratchpkg.child"] is not earlier
    stubs.restore()

    assert sys.modules["scratchpkg.child"] is earlier


# ------------------------------------------------ rule 4/5: lifecycle timing


def test_detach_removes_everything_then_reattach_restores_it(clean_modules):
    stubs = StubSet()
    stubs.install_package("scratchpkg", _REAL_DIR)
    stubs.install_package("scratchpkg.child", _REAL_DIR)

    stubs.detach()
    assert "scratchpkg" not in sys.modules
    assert "scratchpkg.child" not in sys.modules

    stubs.reattach()
    assert "scratchpkg" in sys.modules
    assert (
        getattr(sys.modules["scratchpkg"], "child", None) is sys.modules["scratchpkg.child"]
    ), "reattach must restore parent bindings, not just sys.modules entries"
    stubs.restore()


def test_reattach_installs_parents_before_children(clean_modules):
    """Reverse order silently skips the bind, surfacing later as AttributeError."""
    stubs = StubSet()
    stubs.install_package("scratchpkg", _REAL_DIR)
    stubs.install_package("scratchpkg.child", _REAL_DIR)
    stubs.detach()
    stubs.reattach()
    # The bug this pins: child reattached first finds no parent to bind on.
    assert hasattr(sys.modules["scratchpkg"], "child")
    stubs.restore()


def test_a_preexisting_key_is_never_absent(clean_modules):
    """The leak guard blames whichever file a key *appears* during, so a key that
    existed before must be swapped, not popped and re-added (#13361)."""
    original = types.ModuleType("scratchpkg")
    sys.modules["scratchpkg"] = original

    stubs = StubSet()
    stubs.install_package("scratchpkg", _REAL_DIR)
    stubs.detach()
    assert sys.modules.get("scratchpkg") is original, "detach must put the original back, not remove the key"
    stubs.restore()
    assert sys.modules.get("scratchpkg") is original


def test_restore_returns_sys_modules_to_its_prior_state(clean_modules):
    before = dict(sys.modules)
    stubs = StubSet()
    stubs.install_package("scratchpkg", _REAL_DIR)
    stubs.install_package("scratchpkg.child", _REAL_DIR)
    stubs.restore()
    assert "scratchpkg" not in sys.modules
    assert "scratchpkg.child" not in sys.modules
    assert set(sys.modules) == set(before)


# --------------------------------------------------------- rule 5: real_load


def test_real_load_executes_the_file_and_registers_it(clean_modules, tmp_path):
    source = tmp_path / "leaf.py"
    source.write_text("VALUE = 'loaded for real'\n", encoding="utf-8")

    stubs = StubSet()
    stubs.install_package("scratchpkg", tmp_path)
    module = stubs.real_load("scratchpkg.leaf", source)

    assert module is not None and module.VALUE == "loaded for real"
    assert sys.modules["scratchpkg.leaf"] is module
    assert getattr(sys.modules["scratchpkg"], "leaf", None) is module
    stubs.restore()


# ------------------------------------------- evict + import_real (#13596)


def test_evict_then_import_real_is_fully_undone_by_restore(clean_modules, tmp_path, monkeypatch):
    pkg_dir = tmp_path / "scratchpkg"
    pkg_dir.mkdir()
    (pkg_dir / "__init__.py").write_text("VALUE = 1\n", encoding="utf-8")
    (pkg_dir / "leaf.py").write_text("from . import child\n", encoding="utf-8")
    (pkg_dir / "child.py").write_text("X = 2\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    importlib.invalidate_caches()

    stale = types.ModuleType("scratchpkg")
    stale.__path__ = []  # type: ignore[attr-defined]
    sys.modules["scratchpkg"] = stale
    before = dict(sys.modules)

    stubs = StubSet()
    stubs.evict("scratchpkg")
    assert "scratchpkg" not in sys.modules
    real = stubs.import_real("scratchpkg.leaf")
    assert real.child.X == 2
    assert sys.modules["scratchpkg"] is not stale

    stubs.restore()
    assert sys.modules["scratchpkg"] is stale
    assert "scratchpkg.leaf" not in sys.modules
    assert "scratchpkg.child" not in sys.modules
    assert set(sys.modules) == set(before)


def test_evict_only_stubs_leaves_a_genuine_module_in_place(clean_modules):
    stub = types.ModuleType("scratchpkg")
    stub.__path__ = []  # type: ignore[attr-defined]
    genuine = types.ModuleType("scratchpkg.child")
    genuine.__file__ = str(_REAL_DIR / "child.py")
    sys.modules["scratchpkg"] = stub
    sys.modules["scratchpkg.child"] = genuine

    stubs = StubSet()
    stubs.evict("scratchpkg", only_stubs=True)
    assert "scratchpkg" not in sys.modules
    assert sys.modules["scratchpkg.child"] is genuine

    stubs.restore()
    assert sys.modules["scratchpkg"] is stub
    assert sys.modules["scratchpkg.child"] is genuine


def test_import_real_restore_unbinds_the_leaf_from_a_preexisting_parent(clean_modules, tmp_path, monkeypatch):
    """The import binds ``parent.leaf``; restore must drop it, or ``from parent import leaf`` is stale."""
    pkg_dir = tmp_path / "scratchpkg"
    pkg_dir.mkdir()
    (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
    (pkg_dir / "leaf.py").write_text("X = 1\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    importlib.invalidate_caches()
    parent = importlib.import_module("scratchpkg")
    assert "scratchpkg.leaf" not in sys.modules and not hasattr(parent, "leaf")

    stubs = StubSet()
    stubs.evict("scratchpkg.leaf", descendants=False)
    assert stubs.import_real("scratchpkg.leaf").X == 1
    assert parent.leaf.X == 1

    stubs.restore()
    assert "scratchpkg.leaf" not in sys.modules
    assert not hasattr(parent, "leaf"), "restore left the leaf bound on its parent package"


def test_import_real_restore_keeps_a_value_a_transitive_import_rebinds(clean_modules, tmp_path, monkeypatch):
    """``leaf`` imports ``scratchpkg.sibling``: the import rebinds ``scratchpkg.sibling`` over a value the
    package already held. Restore puts that value back, it does not delete the attribute."""
    pkg_dir = tmp_path / "scratchpkg"
    pkg_dir.mkdir()
    (pkg_dir / "__init__.py").write_text("sibling = 'held-before'\n", encoding="utf-8")
    (pkg_dir / "leaf.py").write_text("import scratchpkg.sibling\n", encoding="utf-8")
    (pkg_dir / "sibling.py").write_text("Y = 1\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    importlib.invalidate_caches()
    parent = importlib.import_module("scratchpkg")
    assert parent.sibling == "held-before"

    stubs = StubSet()
    stubs.import_real("scratchpkg.leaf")
    assert parent.sibling.Y == 1  # the import rebound it to the submodule

    stubs.restore()
    assert "scratchpkg.sibling" not in sys.modules and "scratchpkg.leaf" not in sys.modules
    assert parent.sibling == "held-before", "restore deleted a value the package held before the import"
    assert not hasattr(parent, "leaf")


# ------------------------------------------- #23065: a real-source failure is loud


@pytest.fixture
def scratch_module():
    """Drop the scratch module name around a test, so a failed assertion cannot leak it."""
    name = "scratch_real_load_probe"
    sys.modules.pop(name, None)
    yield name
    sys.modules.pop(name, None)


def test_a_real_source_import_error_fails_loudly_naming_the_module(scratch_module, tmp_path):
    source = tmp_path / "probe.py"
    source.write_text("import a_package_that_is_not_installed_23065\n", encoding="utf-8")

    with pytest.raises(RealLoadError, match=scratch_module) as caught:
        real_load_and_bind(scratch_module, source)

    assert "a_package_that_is_not_installed_23065" in str(caught.value), "the original error must be named"
    assert isinstance(caught.value.__cause__, ImportError)
    assert scratch_module not in sys.modules, "a failed load must not leave a half-executed module behind"


def test_a_failed_real_load_puts_the_previous_stub_back(scratch_module, tmp_path):
    source = tmp_path / "probe.py"
    source.write_text("raise ValueError('boom')\n", encoding="utf-8")
    previous = module_stubs.make_pkg_stub(scratch_module)
    sys.modules[scratch_module] = previous

    with pytest.raises(RealLoadError, match="ValueError: boom"):
        real_load_and_bind(scratch_module, source)

    assert sys.modules[scratch_module] is previous


def test_an_allowlisted_optional_dependency_still_stubs(scratch_module, tmp_path, monkeypatch):
    source = tmp_path / "probe.py"
    source.write_text("import an_optional_package_23065\n", encoding="utf-8")
    optional = frozenset({"an_optional_package_23065"})
    monkeypatch.setattr(module_stub_loaders, "OPTIONAL_REAL_LOAD_DEPENDENCIES", optional)

    real_load_and_bind(scratch_module, source)

    assert isinstance(sys.modules[scratch_module], types.ModuleType)
    assert "__file__" not in vars(sys.modules[scratch_module]), "the optional gap must yield a stub, not a real load"


def test_a_missing_source_file_still_stubs(scratch_module, tmp_path):
    real_load_and_bind(scratch_module, tmp_path / "does_not_exist.py")

    assert scratch_module in sys.modules


# ------------------------------------------- owns / own_imported_since (#23287)


def _import_two_scratch_modules(stubs, tmp_path, monkeypatch, snap_roots=("scratchpkg",)):
    """Snapshot, then import a package with two leaves; returns the snapshot taken before the import."""
    pkg = tmp_path / "scratchpkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "leaf.py").write_text("VALUE = 1\n", encoding="utf-8")
    (pkg / "sibling.py").write_text("VALUE = 2\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    snap = stubs.snapshot(snap_roots)
    importlib.import_module("scratchpkg.leaf")
    importlib.import_module("scratchpkg.sibling")
    return snap


def test_owns_is_true_only_for_what_the_set_installed(clean_modules):
    stubs = StubSet()
    stubs.install_module("scratchpkg.leaf", types.ModuleType("scratchpkg.leaf"))
    assert stubs.owns("scratchpkg.leaf")
    assert not stubs.owns("scratchpkg.sibling")
    stubs.restore()


def test_own_imported_since_honours_the_should_own_predicate(clean_modules, tmp_path, monkeypatch):
    stubs = StubSet()
    snap = _import_two_scratch_modules(stubs, tmp_path, monkeypatch)
    stubs.own_imported_since(snap, lambda key, _mod: key == "scratchpkg.leaf")
    assert stubs.owns("scratchpkg.leaf")
    assert not stubs.owns("scratchpkg.sibling"), "a module the predicate rejects stays unowned"
    stubs.restore()


def test_own_imported_since_owns_only_modules_added_after_the_snapshot(clean_modules, tmp_path, monkeypatch):
    before = types.ModuleType("scratchpkg.child")
    sys.modules["scratchpkg.child"] = before
    stubs = StubSet()
    snap = _import_two_scratch_modules(stubs, tmp_path, monkeypatch)
    stubs.own_imported_since(snap, lambda _key, _mod: True)
    assert not stubs.owns("scratchpkg.child"), "a key loaded before the snapshot is not ours to remove"
    assert stubs.owns("scratchpkg.leaf") and stubs.owns("scratchpkg.sibling")
    stubs.restore()
    assert sys.modules["scratchpkg.child"] is before


def test_restore_removes_what_own_imported_since_took(clean_modules, tmp_path, monkeypatch):
    stubs = StubSet()
    snap = _import_two_scratch_modules(stubs, tmp_path, monkeypatch)
    stubs.own_imported_since(snap, lambda key, _mod: key.startswith("scratchpkg"))
    stubs.restore()
    assert "scratchpkg.leaf" not in sys.modules and "scratchpkg.sibling" not in sys.modules
    assert "scratchpkg" not in sys.modules
