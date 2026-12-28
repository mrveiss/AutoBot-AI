# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Whether importing an ``entry_point`` stays in its own package (#24017). Nothing is executed to tell.

A package's ``plugin.json`` chooses the dotted name the loader imports, and an import runs every module on the
way to it that is not imported yet. Each of those has to lie in the directory that holds the ``plugin.json``.
A namespace package runs nothing, so it may lie above (``plugins.core_plugins.*``).

The name is walked the way the import system walks it, rather than loading a chosen file under that name: an
imported module keeps its identity, a package's ``__init__.py`` and relative imports work as for any package,
and a namespace shared with other installed code stays shared.
"""

from __future__ import annotations

import os
import pkgutil
import sys
from collections.abc import Sequence
from importlib.machinery import ModuleSpec, PathFinder
from pathlib import Path


def is_inside(path: Path | str, plugin_dir: Path) -> bool:
    """Whether *path*, with its links followed, lies in *plugin_dir*."""
    return Path(path).resolve().is_relative_to(plugin_dir.resolve())


def resolves_outside(entry_point: str, plugin_dir: Path) -> bool:
    """Whether importing *entry_point* would run, or answer with, a module that is not in *plugin_dir*.

    False also when the import finds nothing under that name after running only the package's own modules: the
    loader then reads *plugin_dir*'s own file.
    """
    parts = entry_point.split(".")
    if not all(parts):
        return True
    if entry_point in sys.modules:
        module = sys.modules[entry_point]
        return module is not None and not _all_inside(_places(module), plugin_dir)
    search: list[str] | None = None
    for depth in range(1, len(parts) + 1):
        name, leaf = ".".join(parts[:depth]), depth == len(parts)
        if name in sys.modules:  # already run; None there stops the import
            search = list(getattr(sys.modules[name], "__path__", []))
        else:
            spec = _find(name, search)
            if spec is None:
                return False
            search = list(spec.submodule_search_locations or [])
            if spec.loader is None or spec.origin == "namespace":  # runs nothing
                if leaf:
                    return not _all_inside(search, plugin_dir)
            elif not (spec.has_location and is_inside(str(spec.origin), plugin_dir)):
                return True
        if not search:  # not a package: the import stops here
            return False
    return False


def _places(module: object) -> list[str]:
    file = getattr(module, "__file__", None)
    return [file] if file else list(getattr(module, "__path__", []))


def _all_inside(places: Sequence[str], plugin_dir: Path) -> bool:
    return bool(places) and all(is_inside(place, plugin_dir) for place in places)


def _find(name: str, search: list[str] | None) -> ModuleSpec | None:
    """What the import system would find for *name*, without importing it or its parents."""
    for finder in sys.meta_path:
        if finder is PathFinder:  # it cannot describe a namespace whose parent is not imported
            spec = _on_path(name, sys.path if search is None else search)
        else:
            find = getattr(finder, "find_spec", None)
            spec = find(name, search) if find is not None else None
        if spec is not None:
            return spec
    return None


def _on_path(name: str, search: Sequence[str]) -> ModuleSpec | None:
    """The first module or package *name* in *search*, else the namespace its directories there make up."""
    portions: list[str] = []
    for entry in search:
        finder = pkgutil.get_importer(entry or os.getcwd())
        spec = finder.find_spec(name) if finder is not None else None
        if spec is None:
            continue
        if spec.loader is not None:
            return spec
        portions.extend(spec.submodule_search_locations or [])
    if not portions:
        return None
    namespace = ModuleSpec(name, None, is_package=True)
    namespace.submodule_search_locations = portions
    return namespace
