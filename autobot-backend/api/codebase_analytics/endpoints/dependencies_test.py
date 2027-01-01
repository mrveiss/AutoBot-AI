# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Relative-import resolution in the dependency graph endpoint (#17583)."""

import ast
import asyncio
import inspect
import json
from unittest.mock import AsyncMock, patch

import pytest

from api.codebase_analytics.endpoints import dependencies

_STDLIB = {"os", "sys"}


def _cycles(files: dict[str, str]) -> list[dict]:
    """Run the endpoint's own pipeline (runtime imports -> index -> cycles) over ``files``."""
    modules = {rel: {} for rel in files}
    rels = []
    for rel, source in files.items():
        module_path = dependencies._importer_module_path(rel)
        for target in dependencies._extract_runtime_imports(ast.parse(source), module_path):
            rels.append({"source": rel, "target": target})
    return dependencies._detect_circular_deps(rels, dependencies._build_module_index(modules))


def test_relative_and_absolute_same_name_form_no_phantom_cycle():
    files = {
        "backend/plugin_manager.py": "from shared.plugin_sdk import PluginManager\n",
        "shared/plugin_sdk/__init__.py": "from .plugin_manager import PluginManager\n",
        "shared/plugin_sdk/plugin_manager.py": "from .base import Base\n",
        "shared/plugin_sdk/base.py": "X = 1\n",
    }
    assert _cycles(files) == []


def test_real_cycle_through_from_dot_import_is_found():
    files = {
        "shared/pkg/__init__.py": "",
        "shared/pkg/a.py": "from . import b\n",
        "shared/pkg/b.py": "from . import a\n",
    }
    assert len(_cycles(files)) == 1


def test_relative_imports_are_never_counted_as_external_dependencies():
    tree = ast.parse("from .requests import X\nfrom . import helpers\nfrom numpy import y\n")
    imports, external = dependencies._extract_imports_from_ast(tree, _STDLIB, "pkg.sub.mod")
    assert sorted(imports) == ["numpy", "pkg.sub.helpers", "pkg.sub.requests"]
    assert external == {"numpy": 1}


@pytest.mark.asyncio
async def test_the_answer_names_the_scanned_tree_without_its_path(tmp_path):
    """#17583: the page's report says which tree it read; no filesystem path leaves the server."""
    await asyncio.to_thread((tmp_path / "mod.py").write_text, "import os\n", encoding="utf-8")
    with (
        patch.object(dependencies, "get_code_collection", return_value=None),
        patch.object(dependencies, "resolve_scan_root", AsyncMock(return_value=tmp_path)),
    ):
        answer = await inspect.unwrap(dependencies.get_dependencies)(source_id="A")
    assert set(answer["dependency_data"]["analyzed_tree"]) == {"kind", "commit"}
    assert answer["dependency_data"]["analyzed_tree"]["kind"] == "directory"
    assert str(tmp_path) not in json.dumps(answer)
