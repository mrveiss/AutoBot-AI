# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The conftest's module stubs must not outlive this directory (#16069).

`autobot-slm-backend/conftest.py` installs MagicMock stubs for imports its tests
cannot satisfy. They used to stay in `sys.modules` for the whole process — **50
keys**, measured — so a test collected afterwards that imported `sqlalchemy`,
`models`, `services` or `user_management` silently received a mock. That is the
failure mode worth naming: **a test passing against a MagicMock ORM is
indistinguishable from one passing against the real thing**, so the leak did not
announce itself as a failure anywhere.

It was not theoretical. Collecting `autobot-slm-backend/` before `repo_tests/`
produced 8 collection errors in `repo_tests/`; collecting `repo_tests/` alone
produced none. After the fix: 0 leaked keys, 5 errors, and 0 new ones — the
three that cleared were `api_key_has_scope_behaviour_16040`,
`config_dir_resolves_14892` and `sdk_response_parsing`.

These tests exercise the lifetime manager directly rather than driving pytest,
because the interesting behaviour is the identity-checked withdrawal, and a test
that spawned a nested pytest session would measure the harness more than the
rule.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from _slm_stub_lifetime import PLUGIN_NAME, StubLifetime, register_stub_lifetime

#: ``lifetime.install(`` call sites across ``conftest.py`` and ``testkit/slm_conftest_stubs.py`` (#16069, #23141).
_INSTALL_SITES = 5


class _Node:
    """The slice of a pytest collector/item the manager reads."""

    def __init__(self, path: Path) -> None:
        self.path = path


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "slm"
    (root / "services").mkdir(parents=True)
    return root


@pytest.fixture
def stub() -> ModuleType:
    module = ModuleType("acme_stub_16069")
    module.__spec__ = None  # type: ignore[assignment]
    return module


def _installed(name: str = "acme_stub_16069") -> bool:
    return name in sys.modules


@pytest.fixture(autouse=True)
def _no_residue() -> None:
    """This file must not leak the key it tests with — that would be ironic."""
    yield
    sys.modules.pop("acme_stub_16069", None)


class TestTheKeyIsWithdrawnOutsideTheTree:
    def test_a_node_outside_the_tree_drops_the_stub(self, tree: Path, stub: ModuleType) -> None:
        manager = StubLifetime(tree, {"acme_stub_16069": stub})

        manager.pytest_collectstart(_Node(tree.parent / "repo_tests"))

        assert not _installed(), "the stub outlived its directory's collection"

    def test_a_node_inside_the_tree_restores_the_stub(self, tree: Path, stub: ModuleType) -> None:
        manager = StubLifetime(tree, {"acme_stub_16069": stub})
        manager.drop()
        assert not _installed()

        manager.pytest_collectstart(_Node(tree / "services" / "x_test.py"))

        assert sys.modules.get("acme_stub_16069") is stub

    def test_the_run_phase_is_covered_too(self, tree: Path, stub: ModuleType) -> None:
        # Modules are imported during COLLECTION, but `patch("services.x.y")`
        # and in-function imports resolve during the RUN, so both hooks matter.
        manager = StubLifetime(tree, {"acme_stub_16069": stub})

        manager.pytest_runtest_setup(_Node(tree / "services" / "x_test.py"))
        assert sys.modules.get("acme_stub_16069") is stub

        manager.pytest_runtest_setup(_Node(tree.parent / "repo_tests" / "y_test.py"))
        assert not _installed()

    def test_the_directory_itself_counts_as_inside(self, tree: Path, stub: ModuleType) -> None:
        manager = StubLifetime(tree, {"acme_stub_16069": stub})

        manager.pytest_collectstart(_Node(tree))

        assert sys.modules.get("acme_stub_16069") is stub


class TestRemovalIsIdentityChecked:
    def test_a_real_module_that_replaced_the_stub_is_left_alone(self, tree: Path, stub: ModuleType) -> None:
        # The guard against over-correcting: deleting a module someone else
        # legitimately imported would be a worse bug than the leak.
        real = ModuleType("acme_stub_16069")
        manager = StubLifetime(tree, {"acme_stub_16069": stub})
        sys.modules["acme_stub_16069"] = real  # something imported the real module over the stub

        manager.pytest_collectstart(_Node(tree.parent / "elsewhere"))

        assert sys.modules.get("acme_stub_16069") is real, "a foreign module was deleted"

    def test_restoring_does_not_displace_what_arrived_meanwhile(self, tree: Path, stub: ModuleType) -> None:
        real = ModuleType("acme_stub_16069")
        manager = StubLifetime(tree, {"acme_stub_16069": stub})
        manager.drop()
        sys.modules["acme_stub_16069"] = real

        manager.pytest_collectstart(_Node(tree / "services"))

        assert sys.modules.get("acme_stub_16069") is real

    def test_dropping_twice_is_harmless(self, tree: Path, stub: ModuleType) -> None:
        manager = StubLifetime(tree, {"acme_stub_16069": stub})

        manager.drop()
        manager.drop()

        assert not _installed()


class TestNodesWithoutAPath:
    def test_a_pathless_node_is_treated_as_foreign(self, tree: Path, stub: ModuleType) -> None:
        # A session-level collector has no path. Treating it as "ours" would
        # keep the stubs alive for the whole run, which is the original defect.
        manager = StubLifetime(tree, {"acme_stub_16069": stub})

        manager.pytest_collectstart(_Node(None))  # type: ignore[arg-type]

        assert not _installed()


_CLAIM_KEY = "acme_claim_16069"


@pytest.fixture
def claim_key():
    """Snapshot the key's slot and put it back: ``monkeypatch.delitem`` on an absent key restores nothing."""
    saved = sys.modules.pop(_CLAIM_KEY, None)
    yield _CLAIM_KEY
    sys.modules.pop(_CLAIM_KEY, None)
    if saved is not None:
        sys.modules[_CLAIM_KEY] = saved


def _module_at(key: str, **attrs: Any) -> ModuleType:
    module = ModuleType(key)
    for attr, value in attrs.items():
        setattr(module, attr, value)
    return module


class TestClaim:
    def test_an_absent_key_may_be_installed(self, tree: Path, claim_key: str) -> None:
        assert StubLifetime(tree).claim(claim_key) is True

    def test_a_module_with_a_path_under_the_root_is_ours(self, tree: Path, claim_key: str) -> None:
        sys.modules[claim_key] = _module_at(claim_key, __path__=[str(tree / "services")])

        assert StubLifetime(tree).claim(claim_key) is False

    def test_a_module_with_a_file_under_the_root_is_ours(self, tree: Path, claim_key: str) -> None:
        sys.modules[claim_key] = _module_at(claim_key, __file__=str(tree / "services" / "mod.py"))

        assert StubLifetime(tree).claim(claim_key) is False

    def test_a_module_stub_instance_is_ours(self, tree: Path, claim_key: str) -> None:
        sys.modules[claim_key] = type("ModuleStub", (ModuleType,), {})(claim_key)

        assert StubLifetime(tree).claim(claim_key) is False

    def test_a_foreign_module_raises_naming_where_it_lives(self, tree: Path, claim_key: str, tmp_path: Path) -> None:
        foreign = tmp_path / "other_component" / "mod.py"
        sys.modules[claim_key] = _module_at(claim_key, __file__=str(foreign))

        with pytest.raises(RuntimeError, match="other_component") as err:
            StubLifetime(tree).claim(claim_key)

        assert claim_key in str(err.value)


def _is_sys_modules(node: ast.AST) -> bool:
    return isinstance(node, ast.Attribute) and node.attr == "modules" and getattr(node.value, "id", "") == "sys"


#: The ``sys.modules`` writes the harness makes on purpose, as ``(kind, key, value)`` source text: real modules,
#: loader results and the multipart dependency fallback, none of them a stub the manager must withdraw. Any other
#: write, whatever its key or value, is a bypass of ``lifetime.install``.
_DELIBERATE_WRITES = frozenset(
    {
        ("set", "'_slm_module_stub'", "_ms_mod"),
        ("set", "_top", "_importlib_util.module_from_spec(_top_spec)"),
        ("set", "f'services.{_name}'", "_mod"),
        ("set", "'_role_cols'", "role_columns_mod"),
        ("set", "name", "real"),
        ("setdefault", "name", "mod"),
        ("setdefault", "'python_multipart'", "_pm_mod"),
    }
)


def _module_writes(tree: ast.AST) -> list[tuple[str, str, str]]:
    """Every ``sys.modules[key] = value`` and ``sys.modules.setdefault(key, value)`` as ``(kind, key, value)`` text."""
    writes = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            writes += [
                ("set", ast.unparse(t.slice), ast.unparse(node.value))
                for t in node.targets
                if isinstance(t, ast.Subscript) and _is_sys_modules(t.value)
            ]
        elif isinstance(node, ast.Call) and ast.unparse(node.func) == "sys.modules.setdefault" and len(node.args) == 2:
            writes.append(("setdefault", ast.unparse(node.args[0]), ast.unparse(node.args[1])))
    return writes


def _executable_install_sites(source: str) -> tuple[int, int]:
    """``(undeclared writes, manager installs)`` among the EXECUTABLE statements of *source*; comments and strings
    never count. An undeclared write is a ``sys.modules`` assignment not in ``_DELIBERATE_WRITES``."""
    tree = ast.parse(source)
    direct = sum(write not in _DELIBERATE_WRITES for write in _module_writes(tree))
    installs = sum(
        isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "install"
        and isinstance(n.func.value, ast.Name)
        and n.func.value.id in {"_LIFETIME", "lifetime"}
        for n in ast.walk(tree)
    )
    return direct, installs


class TestExecutableInstallSites:
    def test_the_managed_install_counts_and_a_direct_write_does_not_pass_as_one(self) -> None:
        managed = 'lifetime.install("services", pkg)\n'
        bypassed = '# lifetime.install("services", pkg)\nsys.modules["services"] = pkg\n'

        assert _executable_install_sites(managed) == (0, 1)
        assert _executable_install_sites(bypassed) == (1, 0)  # the commented call is not a registration

    def test_any_undeclared_write_is_a_bypass_whatever_its_key_or_value(self) -> None:
        assert _executable_install_sites('sys.modules.setdefault("api", pkg)') == (1, 0)
        assert _executable_install_sites("sys.modules[name] = other_var") == (1, 0)  # ``name = real`` alone is declared
        assert _executable_install_sites("sys.modules[name] = real") == (0, 0)
        assert _executable_install_sites("sys.modules.setdefault('python_multipart', _pm_mod)") == (0, 0)


class TestRegistration:
    def test_it_registers_once_and_only_once(self, tree: Path) -> None:
        class _PM:
            def __init__(self) -> None:
                self.registered: list = []

            def hasplugin(self, name: str) -> bool:
                return any(n == name for _, n in self.registered)

            def register(self, plugin: object, name: str) -> None:
                self.registered.append((plugin, name))

        class _Config:
            def __init__(self) -> None:
                self.pluginmanager = _PM()

        config = _Config()
        register_stub_lifetime(config, tree, {})
        register_stub_lifetime(config, tree, {})

        assert [n for _, n in config.pluginmanager.registered] == [PLUGIN_NAME]

    def test_the_conftest_records_every_key_it_installs(self) -> None:
        # The registry is what the manager withdraws; a key installed without
        # being recorded is invisible to it, which is how `services` survived
        # the first version of this fix (it is built by hand, not via `_stub`).
        # #23141: the install sites moved to testkit/slm_conftest_stubs.py; the conftest still holds the loader.
        here = Path(__file__).parent
        sites = [
            _executable_install_sites((here / relative).read_text(encoding="utf-8"))
            for relative in ("conftest.py", "testkit/slm_conftest_stubs.py")
        ]
        installs, records = (sum(counts) for counts in zip(*sites))

        assert installs == 0, "a stub put in sys.modules by hand cannot be withdrawn: use _LIFETIME.install"
        # The exact count, so coverage cannot shrink silently: a site removed or bypassed fails here, and a site
        # added must be counted here on purpose. Sites: _stub, api, services, the registered-name loop, vault_client.
        assert records == _INSTALL_SITES, f"expected {_INSTALL_SITES} manager install sites, found {records}"


class TestWithdrawalRestoresWhatTheStubDisplaced:
    def test_a_displaced_entry_is_put_back_not_deleted(self, tree: Path, stub: ModuleType) -> None:
        earlier = ModuleType("acme_stub_16069")
        sys.modules["acme_stub_16069"] = earlier
        manager = StubLifetime(tree, {"acme_stub_16069": stub})
        assert sys.modules["acme_stub_16069"] is stub

        manager.drop()

        assert sys.modules.get("acme_stub_16069") is earlier
