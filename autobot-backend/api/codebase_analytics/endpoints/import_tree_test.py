# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Tests for the import-tree indexed-store convergence (Issue #12364).

Codebase Analytics ran on two non-shared data mechanisms: a pre-indexed
ChromaDB store (stats/declarations) and a live per-request filesystem walk
(import-tree/call-graph/duplicates/dependencies). These tests assert the
convergence for the import-tree panel: the indexed store is read first, the
live walk is used ONLY as a fallback when the index has no data for the
requested source, and the fallback also triggers a background index job so
the panel self-heals onto the fast path.
"""

import ast
import asyncio
import json
import threading
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from api.codebase_analytics.analyzers import _extract_imports_from_node
from api.codebase_analytics.endpoints import import_tree


def _write_module(directory, filename: str, body: str) -> None:
    (directory / filename).write_text(body, encoding="utf-8")


class TestLoadImportTreeFromIndex:
    """Unit tests for the primary (indexed-store) data path."""

    async def test_returns_none_when_no_collection(self):
        with patch.object(import_tree, "get_code_collection", return_value=None):
            result = await import_tree._load_import_tree_from_index("src-A")
        assert result is None

    async def test_returns_none_when_index_has_no_import_docs(self):
        with (
            patch.object(import_tree, "get_code_collection", return_value=MagicMock()),
            patch.object(import_tree, "get_all_paginated", return_value={"metadatas": []}),
        ):
            result = await import_tree._load_import_tree_from_index("src-A")
        assert result is None

    async def test_builds_bidirectional_tree_from_metadata(self):
        metadatas = [
            {"file_path": "app.py", "imports": json.dumps(["utils"])},
            {"file_path": "utils.py", "imports": json.dumps([])},
        ]
        with (
            patch.object(import_tree, "get_code_collection", return_value=MagicMock()),
            patch.object(import_tree, "get_all_paginated", return_value={"metadatas": metadatas}),
        ):
            result = await import_tree._load_import_tree_from_index("src-A")

        assert result is not None
        file_imports, file_imported_by = result
        assert file_imports["app.py"][0]["module"] == "utils"
        assert file_imports["app.py"][0]["file"] == "utils.py"
        assert file_imported_by["utils.py"][0]["file"] == "app.py"

    async def test_where_filter_scopes_to_source_id(self):
        captured = {}

        def _fake_get_all_paginated(collection, where=None, include=None):
            captured["where"] = where
            return {"metadatas": []}

        with (
            patch.object(import_tree, "get_code_collection", return_value=MagicMock()),
            patch.object(import_tree, "get_all_paginated", side_effect=_fake_get_all_paginated),
        ):
            await import_tree._load_import_tree_from_index("src-A")

        assert captured["where"] == {"$and": [{"type": "import"}, {"source_id": "src-A"}]}


class TestCrossSourceIsolation:
    """#12330: source A's indexed imports must never leak into source B's tree."""

    async def test_two_sources_never_bleed(self):
        all_metadatas = [
            {"file_path": "a_mod.py", "imports": json.dumps([]), "source_id": "A"},
            {"file_path": "b_mod.py", "imports": json.dumps([]), "source_id": "B"},
        ]

        def _fake_get_all_paginated(collection, where=None, include=None):
            wanted = where["$and"][1]["source_id"]
            return {"metadatas": [m for m in all_metadatas if m["source_id"] == wanted]}

        with (
            patch.object(import_tree, "get_code_collection", return_value=MagicMock()),
            patch.object(import_tree, "get_all_paginated", side_effect=_fake_get_all_paginated),
        ):
            result_a = await import_tree._load_import_tree_from_index("A")
            result_b = await import_tree._load_import_tree_from_index("B")

        assert "a_mod.py" in result_a[0]
        assert "b_mod.py" not in result_a[0]
        assert "b_mod.py" in result_b[0]
        assert "a_mod.py" not in result_b[0]


class TestGetImportTreeConvergence:
    """End-to-end: the endpoint prefers the index and falls back correctly."""

    async def test_uses_indexed_data_when_available(self):
        indexed = ({"app.py": []}, {})
        with (
            patch.object(import_tree, "_load_import_tree_from_index", AsyncMock(return_value=indexed)),
            patch.object(import_tree, "trigger_auto_index_if_unindexed", AsyncMock()) as auto_trigger,
            patch.object(import_tree, "_scan_import_tree_live", AsyncMock()) as live_scan,
        ):
            response = await import_tree.get_import_tree(source_id="src-A")

        body = json.loads(response.body)
        assert body["storage_type"] == "chromadb"
        live_scan.assert_not_called()
        auto_trigger.assert_not_called()

    async def test_falls_back_to_live_walk_and_triggers_auto_index_when_unindexed(self):
        with (
            patch.object(import_tree, "_load_import_tree_from_index", AsyncMock(return_value=None)),
            patch.object(import_tree, "trigger_auto_index_if_unindexed", AsyncMock()) as auto_trigger,
            patch.object(import_tree, "_scan_import_tree_live", AsyncMock(return_value=({}, {}, 0))) as live_scan,
        ):
            response = await import_tree.get_import_tree(source_id="src-A")

        body = json.loads(response.body)
        assert body["storage_type"] == "live_walk"
        live_scan.assert_awaited_once_with("src-A")
        auto_trigger.assert_awaited_once_with("src-A")

    async def test_the_named_source_is_the_one_read_and_no_default_is_consulted(self):
        with patch.object(import_tree, "_load_import_tree_from_index", AsyncMock(return_value=({}, {}))) as loader:
            await import_tree.get_import_tree(source_id="named-src")

        loader.assert_awaited_once_with("named-src")


class TestLiveWalkFallbackStillScoped:
    """Regression guard: the fallback path must still honour #12330 scoping
    (resolve_scan_root), not silently widen to the whole AutoBot tree."""

    async def test_live_scan_uses_resolved_source_root(self, tmp_path):
        root_a = tmp_path / "proj_a"
        root_a.mkdir()
        _write_module(root_a, "mod_a.py", "import os\n")

        async def fake_resolve(source_id):
            return root_a if source_id == "A" else tmp_path

        with patch.object(import_tree, "resolve_scan_root", side_effect=fake_resolve):
            file_imports, _file_imported_by, files_read = await import_tree._scan_import_tree_live("A")

        assert "mod_a.py" in file_imports
        assert files_read == 1


class TestRelativeImportLevel:
    """#17583: a relative import resolves against its own package, never a same-named module elsewhere."""

    @staticmethod
    def _tree(source: str, rel_path: str, module_to_file: dict) -> tuple[dict, dict]:
        file_imports: dict = {rel_path: []}
        file_imported_by: dict = {}
        for node in ast.walk(ast.parse(source)):
            import_tree._extract_imports_from_ast(node, module_to_file, rel_path, file_imports, file_imported_by)
        return file_imports, file_imported_by

    def test_same_tail_name_resolves_to_the_sibling_not_the_top_level_module(self):
        rel_paths = ["plugin_manager.py", "shared/plugin_sdk/plugin_manager.py", "shared/plugin_sdk/__init__.py"]
        mapping = import_tree._build_module_to_file_mapping_from_paths(rel_paths)
        imports, imported_by = self._tree("from .plugin_manager import X", "shared/plugin_sdk/__init__.py", mapping)
        assert imports["shared/plugin_sdk/__init__.py"][0]["file"] == "shared/plugin_sdk/plugin_manager.py"
        assert "plugin_manager.py" not in imported_by

    def test_from_dot_import_submodule_records_an_edge(self):
        mapping = import_tree._build_module_to_file_mapping_from_paths(["pkg/a.py", "pkg/base.py"])
        imports, imported_by = self._tree("from . import base", "pkg/a.py", mapping)
        assert imports["pkg/a.py"][0]["file"] == "pkg/base.py"
        assert imported_by["pkg/base.py"][0]["file"] == "pkg/a.py"


class TestPackageMemberImports:
    """``from . import NAME`` where NAME is defined in the package ``__init__`` (#17583)."""

    def _index(self, source: str, rel_path: str, paths: list[str]):
        mapping = import_tree._build_module_to_file_mapping_from_paths(paths)
        imports: dict = {rel_path: []}
        imported_by: dict = {}
        for node in ast.parse(source).body:
            import_tree._extract_imports_from_ast(node, mapping, rel_path, imports, imported_by)
        return imports[rel_path], imported_by

    def test_member_resolves_to_the_package_file(self):
        paths = ["pkg/__init__.py", "pkg/client.py"]
        imports, imported_by = self._index("from . import VALUE\n", "pkg/client.py", paths)
        assert imports[0]["file"] == "pkg/__init__.py"
        assert imports[0]["is_external"] is False
        assert imported_by["pkg/__init__.py"][0]["file"] == "pkg/client.py"

    def test_star_import_targets_the_package_file(self):
        imports, _ = self._index("from . import *\n", "pkg/client.py", ["pkg/__init__.py", "pkg/client.py"])
        assert imports[0]["file"] == "pkg/__init__.py"

    def test_an_exact_submodule_beats_the_package(self):
        paths = ["pkg/__init__.py", "pkg/client.py", "pkg/sub.py"]
        imports, _ = self._index("from . import sub\n", "pkg/client.py", paths)
        assert imports[0]["file"] == "pkg/sub.py"


class TestEveryFileIsRead:
    """#24473: the walk is not cut; only the listed files are, and the summary says how many there are."""

    def test_the_list_is_cut_and_the_totals_are_not(self, tmp_path):
        _write_module(tmp_path, "base.py", "")
        for name in ("one.py", "two.py", "three.py"):
            _write_module(tmp_path, name, "import base\nimport types\n")
        _write_module(tmp_path, "types.py", "")
        with patch.object(import_tree, "_LISTED_FILES", 2):
            result = import_tree._import_tree_result(*import_tree._scan_import_files(tmp_path))

        assert len(result["import_tree"]) == 2
        assert (result["summary"]["total_files"], result["summary"]["files_read"]) == (5, 5)
        assert result["summary"]["most_imported_files"][0] == {"file": "base.py", "count": 3}
        assert [f["count"] for f in result["summary"]["most_imported_files"]][1:] == [0, 0, 0, 0]

    def test_a_file_behind_the_old_limit_of_500_is_read(self, tmp_path):
        """#24541: nothing failed when the walk stopped after 500 files again."""
        _write_module(tmp_path, "filler.py", "")
        _write_module(tmp_path, "tail.py", "import filler\n")
        listed = [tmp_path / "filler.py"] * 500 + [tmp_path / "tail.py"]
        with patch.object(import_tree, "source_python_files", return_value=listed):
            file_imports, _imported_by, files_read = import_tree._scan_import_files(tmp_path)

        assert files_read == 501 and "tail.py" in file_imports

    def test_a_cancelled_walk_reads_no_file(self, tmp_path):
        _write_module(tmp_path, "one.py", "import os\n")
        token = threading.Event()
        token.set()
        with (
            patch.object(import_tree, "read_source_tree") as read,
            pytest.raises(asyncio.CancelledError),
        ):
            import_tree._scan_import_files(tmp_path, token)
        read.assert_not_called()


class TestSubmodulesAndLocalNames:
    """#24541: which file an import is credited to, from a live walk and from the index."""

    @staticmethod
    def _targets(entries: list[str], rel_path: str, paths: list[str]) -> list:
        mapping = import_tree._build_module_to_file_mapping_from_paths(paths)
        targets = [import_tree._stored_target(e, rel_path, mapping) for e in entries]
        return [import_tree._process_import_node(t, mapping)[1] for t in targets]

    def test_from_package_import_submodule_is_the_submodule(self, tmp_path):
        """It was credited to the package."""
        (tmp_path / "pkg").mkdir()
        _write_module(tmp_path / "pkg", "__init__.py", "")
        _write_module(tmp_path / "pkg", "sub.py", "")
        _write_module(tmp_path, "app.py", "from pkg import sub, VALUE\n")

        file_imports = import_tree._scan_import_files(tmp_path)[0]

        assert [i["file"] for i in file_imports["app.py"]] == ["pkg/sub.py", "pkg/__init__.py"]

    def test_a_stored_relative_import_keeps_its_package(self):
        """The index dropped the dots, so ``from .x`` was looked up as a top-level ``x``."""
        paths = ["x.py", "pkg/__init__.py", "pkg/a.py", "pkg/x.py"]
        assert self._targets([".x:name", ".:x"], "pkg/a.py", paths) == ["pkg/x.py", "pkg/x.py"]

    def test_a_relative_import_at_the_top_of_the_source_resolves(self):
        """It needed a package folder above it to resolve at all."""
        assert self._targets([".:b", ".b:name"], "a.py", ["a.py", "b.py"]) == ["b.py", "b.py"]

    def test_the_analyzer_stores_what_a_from_import_names(self):
        node = ast.parse("from ..pkg import one, two\n").body[0]
        assert _extract_imports_from_node(node) == ["..pkg:one", "..pkg:two"]

    def test_a_top_level_module_named_like_a_package_is_found(self):
        """``redis.py`` at the top of the source was always read as the library."""
        assert self._targets(["redis", "redis:Redis"], "a.py", ["a.py", "redis.py"]) == ["redis.py", "redis.py"]
        assert self._targets(["redis"], "a.py", ["a.py", "db/redis.py"]) == [None]
        packaged = ["db/redis.py", "redis/__init__.py", "a.py"]  # the nested file is listed first
        assert self._targets(["redis"], "a.py", packaged) == ["redis/__init__.py"]

    def test_only_the_submodules_own_file_is_credited(self):
        """A nested file ending in the same names was taken for the submodule."""
        paths = ["pkg/__init__.py", "other/pkg/sub.py", "a.py"]
        assert self._targets(["pkg:sub"], "a.py", paths) == ["pkg/__init__.py"]

    def test_in_a_source_with_two_roots_the_submodule_of_the_resolved_package_is_credited(self):
        """``from utils import config`` under a service folder was credited to the package."""
        own = ["backend/utils/__init__.py", "backend/utils/config.py", "backend/app.py"]
        paths = ["tools/other/utils/config.py", *own]  # the unrelated file is listed first
        assert self._targets(["utils:config"], "backend/app.py", paths) == ["backend/utils/config.py"]
        without = ["tools/other/utils/config.py", "backend/utils/__init__.py", "backend/app.py"]
        assert self._targets(["utils:config"], "backend/app.py", without) == ["backend/utils/__init__.py"]

    def test_a_relative_import_is_never_a_library(self):
        """``from . import types`` was read as the standard library's module."""
        mapping = import_tree._build_module_to_file_mapping_from_paths(["a.py", "types.py"])
        imports: dict = {"a.py": []}
        node = ast.parse("from . import types\n").body[0]

        import_tree._extract_imports_from_ast(node, mapping, "a.py", imports, {})

        assert imports["a.py"] == [{"module": "types", "file": "types.py", "is_external": False}]
