# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The loader imports a module of the package that names it, and nothing else (#24017)."""

import asyncio
import sys
from importlib.machinery import ModuleSpec

import pytest

from autobot_shared.plugin_sdk.base import PluginManifest
from autobot_shared.plugin_sdk.entry_resolution import resolves_outside
from autobot_shared.plugin_sdk.loader import PluginLoader

_PLUGIN = """from autobot_shared.plugin_sdk.base import BasePlugin


class Entry(BasePlugin):
    async def initialize(self) -> None:
        pass

    async def shutdown(self) -> None:
        pass
"""


@pytest.fixture(autouse=True)
def _forget_imports():
    before = set(sys.modules)
    yield
    for name in [name for name in set(sys.modules) - before if name.startswith("entry_")]:
        del sys.modules[name]


def _package(root, name="entry_own"):
    (root / name).mkdir()
    return root / name


def _elsewhere(tmp_path, monkeypatch):
    (tmp_path / "entry_other.py").write_text(_PLUGIN, encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))


@pytest.mark.parametrize("entry", ["entry_other", "os.path", "sys", ".main", "entry_own..main"])
def test_an_entry_point_that_leads_elsewhere_is_not_imported(tmp_path, monkeypatch, entry) -> None:
    _elsewhere(tmp_path, monkeypatch)
    package = _package(tmp_path)

    assert resolves_outside(entry, package)
    assert PluginLoader(plugin_dirs=[package])._import_plugin_class(entry, package) is None
    assert "entry_other" not in sys.modules


@pytest.mark.parametrize("parent", ["entry_parent/__init__.py", "entry_parent.py"])
def test_an_installed_parent_is_not_run_to_reach_the_package_s_own_file(tmp_path, monkeypatch, parent) -> None:
    ran = tmp_path / "ran"
    installed = tmp_path / "installed" / parent
    installed.parent.mkdir(parents=True)
    installed.write_text(f"open({str(ran)!r}, 'w').close()\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path / "installed"))
    package = _package(tmp_path)
    (package / "real.py").write_text(_PLUGIN, encoding="utf-8")

    assert PluginLoader(plugin_dirs=[package])._import_plugin_class("entry_parent.real", package) is None
    assert not ran.exists()


class _Finder:
    """Finds ``entry_virtual`` for a loader that says nothing about where its code is."""

    def __init__(self) -> None:
        self.ran: list[str] = []

    def find_spec(self, name, path=None, target=None):
        return ModuleSpec(name, self, is_package=True) if name == "entry_virtual" else None

    def create_module(self, spec):
        return None

    def exec_module(self, module) -> None:
        self.ran.append(module.__name__)


def test_a_parent_whose_loader_names_no_place_is_not_run(tmp_path, monkeypatch) -> None:
    finder = _Finder()
    monkeypatch.setattr(sys, "meta_path", [finder, *sys.meta_path])
    package = _package(tmp_path)
    (package / "real.py").write_text(_PLUGIN, encoding="utf-8")

    assert PluginLoader(plugin_dirs=[package])._import_plugin_class("entry_virtual.real", package) is None
    assert finder.ran == []


def test_nested_namespace_packages_load(tmp_path, monkeypatch) -> None:
    package = tmp_path / "entry_acme" / "entry_foo"
    package.mkdir(parents=True)
    (package / "main.py").write_text(_PLUGIN, encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    loader = PluginLoader(plugin_dirs=[package])

    assert loader._import_plugin_class("entry_acme.entry_foo.main", package).__name__ == "Entry"


def test_a_package_with_no_directory_is_not_imported(tmp_path, monkeypatch) -> None:
    package = _package(tmp_path)
    ran = tmp_path / "ran"
    (package / "main.py").write_text(f"open({str(ran)!r}, 'w').close()\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    manifest = PluginManifest(
        name="entry_own", version="1.0.0", display_name="E", description="e", author="a", entry_point="entry_own.main"
    )

    assert asyncio.run(PluginLoader([]).load_plugin(manifest)) is None  # never discovered
    gone = tmp_path / "entry_gone"
    assert PluginLoader([])._import_plugin_class("entry_own.main", gone) is None
    assert not ran.exists() and "entry_own.main" not in sys.modules


def test_a_file_that_is_a_link_out_of_the_package_is_not_executed(tmp_path) -> None:
    (tmp_path / "entry_target.py").write_text(_PLUGIN, encoding="utf-8")
    package = _package(tmp_path)
    (package / "main.py").symlink_to(tmp_path / "entry_target.py")

    assert PluginLoader(plugin_dirs=[package])._import_plugin_class("entry_own.main", package) is None
    assert "entry_own.main" not in sys.modules


def test_the_package_s_own_module_loads_also_from_a_linked_directory(tmp_path) -> None:
    package = _package(tmp_path, "entry_real")
    (package / "main.py").write_text(_PLUGIN, encoding="utf-8")
    link = tmp_path / "entry_linked"
    link.symlink_to(package)
    loader = PluginLoader(plugin_dirs=[link])

    for _time in range(2):  # the second import finds it in sys.modules
        assert loader._import_plugin_class("entry_own.main", link).__name__ == "Entry"
