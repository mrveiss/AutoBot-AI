# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Level-aware module dependencies in the architectural analyser (#17583).

``from .plugin_manager import X`` used to be recorded as the bare name
``plugin_manager`` and matched an unrelated top-level ``plugin_manager.py``,
reporting a cycle that does not exist.
"""

import ast

from code_analysis.src.architectural_analysis.component_discovery import ComponentDiscovery
from code_analysis.src.architectural_analysis.dependency_analyzer import ComponentDependencyAnalyzer

_DEPS = ComponentDependencyAnalyzer()


def _deps(source: str, module_path: str | None) -> list[str]:
    return _DEPS.extract_module_dependencies(ast.parse(source), module_path)


def test_relative_import_resolves_against_the_package_init():
    got = _deps("from .plugin_manager import PluginManager", "shared.plugin_sdk.__init__")
    assert got == ["shared.plugin_sdk.plugin_manager"]


def test_absolute_import_of_the_same_tail_is_unchanged():
    assert _deps("from plugin_manager import PluginManager", "shared.plugin_sdk.__init__") == ["plugin_manager"]


def test_level_two_import():
    assert _deps("from ..outer.thing import X", "pkg.inner.mod") == ["pkg.outer.thing"]


def test_from_dot_import_submodule_produces_an_edge():
    assert _deps("from . import base", "pkg.sub.mod") == ["pkg.sub.base"]


def test_unresolvable_relative_import_is_dropped_not_guessed():
    assert _deps("from .plugin_manager import X", None) == []


def _write(root, rel: str, body: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


async def test_same_named_sibling_modules_in_different_packages_form_no_cycle(tmp_path):
    """The reported case: backend ``plugin_manager`` -> sdk package -> sdk ``plugin_manager``."""
    _write(tmp_path, "backend/plugin_manager.py", "from shared.plugin_sdk import PluginManager\n")
    _write(tmp_path, "shared/__init__.py", "")
    _write(tmp_path, "shared/plugin_sdk/__init__.py", "from .plugin_manager import PluginManager\n")
    _write(tmp_path, "shared/plugin_sdk/plugin_manager.py", "from . import base\n\nclass PluginManager: ...\n")
    _write(tmp_path, "shared/plugin_sdk/base.py", "X = 1\n")

    components = await ComponentDiscovery().discover_components(str(tmp_path), ["**/*.py"])
    modules = [c for c in components if c.component_type == "module"]
    graph = {c.graph_key: c.dependencies for c in modules}
    assert {c.name for c in modules} == {"plugin_manager", "__init__", "base"}  # display name stays the stem

    assert "shared.plugin_sdk.plugin_manager" in graph["shared.plugin_sdk"]
    assert "shared.plugin_sdk.base" in graph["shared.plugin_sdk.plugin_manager"]
    assert _DEPS.detect_circular_dependencies(graph) == []


def test_a_real_cycle_through_from_dot_import_is_still_found():
    graph = {
        "pkg.a": _deps("from . import b", "pkg.a"),
        "pkg.b": _deps("from . import a", "pkg.b"),
    }
    assert _DEPS.detect_circular_dependencies(graph) != []
