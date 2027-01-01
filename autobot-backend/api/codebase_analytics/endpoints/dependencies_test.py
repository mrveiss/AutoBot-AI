# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Relative-import resolution in the dependency graph endpoint (#17583)."""

import ast
import asyncio
import inspect
import json
import threading
from unittest.mock import AsyncMock, patch

import pytest

from api.codebase_analytics import import_graph
from api.codebase_analytics.endpoints import dependencies

_STDLIB = {"os", "sys"}


def _cycles(files: dict[str, str]) -> list[dict]:
    """Run the endpoint's own pipeline (runtime imports -> index -> cycles) over ``files``."""
    modules = {rel: {} for rel in files}
    rels = []
    for rel, source in files.items():
        module_path = dependencies._importer_module_path(rel)
        for target, member in dependencies._extract_runtime_imports(ast.parse(source), module_path):
            rels.append({"source": rel, "target": target, "member": member})
    return dependencies._detect_circular_deps(rels, dependencies._build_module_index(modules))[0]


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


@pytest.mark.parametrize(
    "statement",
    [
        "from .missing.rate_limiter import Limiter\n",
        "from shared.pkg.missing import Limiter\n",
        "import shared.pkg.missing\n",
    ],
)
def test_an_import_of_a_missing_submodule_invents_no_loop(statement):
    """#24473: the module that is not there is not the package's ``__init__``."""
    files = {"shared/pkg/__init__.py": "from .base import Base\n", "shared/pkg/base.py": statement}
    assert _cycles(files) == []


@pytest.mark.parametrize("statement", ["from shared.pkg import VALUE\n", "from . import VALUE\n"])
def test_a_name_imported_from_the_package_is_an_edge_to_it(statement):
    files = {"shared/pkg/__init__.py": "from .base import Base\n", "shared/pkg/base.py": statement}
    assert [c["length"] for c in _cycles(files)] == [2]


@pytest.mark.parametrize(
    "deferred",
    [
        "def f():\n    from pkg import b\n    import pkg.b\n",
        "if TYPE_CHECKING:\n    import pkg.b\n",
        "if typing.TYPE_CHECKING:\n    import pkg.b\n",
    ],
)
def test_a_deferred_import_makes_no_loop(deferred):
    """#24541: one way round is a real import, so breaking either filter alone closes the loop."""
    assert _cycles({"pkg/a.py": deferred, "pkg/b.py": "import pkg.a\n"}) == []


def test_a_relative_import_that_reaches_the_top_of_the_source_counts():
    """#24541: ``from . import b`` in a top-level file was dropped."""
    files = {"a.py": "from . import b\n", "b.py": "from .a import X\n"}
    assert [c["modules"] for c in _cycles(files)] == [["a.py", "b.py", "a.py"]]
    assert dependencies._extract_imports_from_ast(ast.parse(files["a.py"]), _STDLIB, "a")[0] == ["b"]
    beyond = ast.parse("from ..x import y\n")
    assert dependencies._extract_imports_from_ast(beyond, _STDLIB, "a")[0] == []
    assert dependencies._extract_runtime_imports(beyond, "a") == []


def test_the_else_of_type_checking_runs_at_load():
    """#24541: it was filtered out with the body."""
    files = {"pkg/a.py": "if TYPE_CHECKING:\n    pass\nelse:\n    import pkg.b\n", "pkg/b.py": "import pkg.a\n"}
    assert len(_cycles(files)) == 1


def test_a_loop_longer_than_the_limit_leaves_the_search_incomplete():
    """#24541: it was not looked for, and the answer said the search was complete."""
    ring = {str(i): {str((i + 1) % 7)} for i in range(7)}
    assert import_graph.find_import_loops(ring) == ([], False)
    assert import_graph.find_import_loops(ring, max_depth=6)[1] is True


@pytest.mark.asyncio
async def test_the_store_is_read_and_the_graph_built_off_the_event_loop(tmp_path):
    """#24541: both blocked the event loop on a large source."""
    threads = []

    def _rows(*_args, **_kwargs):
        threads.append(threading.current_thread())
        return {"metadatas": []}

    def _index(_modules):
        threads.append(threading.current_thread())
        return {}

    with (
        patch.object(dependencies, "get_code_collection", return_value=object()),
        patch.object(dependencies, "get_all_paginated", _rows),
        patch.object(dependencies, "_build_module_index", _index),
        patch.object(dependencies, "resolve_scan_root", AsyncMock(return_value=tmp_path)),
    ):
        await inspect.unwrap(dependencies.get_dependencies)(source_id="A")

    assert len(threads) == 2 and threading.main_thread() not in threads


def test_every_loop_of_a_component_is_counted_once():
    graph = {"a": {"b", "c"}, "b": {"a", "c"}, "c": {"a", "b"}, "d": {"a"}}
    loops, complete = import_graph.find_import_loops(graph)
    assert complete
    assert [loop["length"] for loop in loops] == [2, 2, 2, 3, 3]


def test_a_search_that_runs_out_of_steps_says_so():
    graph = {"a": {"b"}, "b": {"a"}}
    assert import_graph.find_import_loops(graph, steps=1) == ([], False)


def test_the_answer_cuts_the_list_and_keeps_the_total():
    loops = [{"length": 2}] * 60
    answer = dependencies._build_visualization_graph({}, [], {}, (loops, True), {}, {})["dependency_data"]
    assert len(answer["circular_dependencies"]) == 50
    assert answer["summary"]["circular_dependency_count"] == 60


def _lay_out_source(root, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


@pytest.mark.asyncio
async def test_a_loop_behind_the_old_limit_is_found_and_every_file_is_counted(tmp_path):
    """#24473: the old scan stopped after 1,500 files; the walk order puts the loop after them here."""
    loop = {"tail/a.py": "import tail.b\n", "tail/b.py": "import tail.a\n", "tail/broken.py": "def (\n"}
    await asyncio.to_thread(_lay_out_source, tmp_path, {"filler.py": "", **loop})
    listed = [tmp_path / "filler.py"] * 1500 + [tmp_path / rel for rel in loop]
    with (
        patch.object(dependencies, "get_code_collection", return_value=None),
        patch.object(dependencies, "resolve_scan_root", AsyncMock(return_value=tmp_path)),
        patch.object(dependencies, "source_python_files", return_value=listed),
    ):
        answer = await inspect.unwrap(dependencies.get_dependencies)(source_id="A")
    data = answer["dependency_data"]
    assert [c["modules"] for c in data["circular_dependencies"]] == [["tail/a.py", "tail/b.py", "tail/a.py"]]
    assert (data["summary"]["files_found"], data["summary"]["files_read"]) == (1503, 1502)


def test_a_module_name_held_by_two_roots_resolves_inside_the_importers_own():
    files = {
        "first-backend/db/base.py": "X = 1\n",
        "first-backend/db/session.py": "from db.base import X\n",
        "second-backend/db/base.py": "from db.session import X\n",
        "second-backend/db/session.py": "from db.base import X\n",
        "tools/nested/worker/db/base.py": "import db.session\n",
        "tools/nested/worker/db/session.py": "import db.base\n",
    }
    assert sorted(c["modules"][:2] for c in _cycles(files)) == [
        ["second-backend/db/base.py", "second-backend/db/session.py"],
        ["tools/nested/worker/db/base.py", "tools/nested/worker/db/session.py"],
    ]


def test_a_loop_through_from_package_import_submodule_is_found():
    files = {"pkg/__init__.py": "", "pkg/a.py": "from pkg import b\n", "pkg/b.py": "from pkg import a\n"}
    assert [c["modules"] for c in _cycles(files)] == [["pkg/a.py", "pkg/b.py", "pkg/a.py"]]


@pytest.mark.asyncio
async def test_an_abandoned_scan_reads_no_further_file(tmp_path):
    """#24473: the route's deadline cancels the await; the thread must stop too."""
    await asyncio.to_thread(_lay_out_source, tmp_path, {"a.py": "", "b.py": ""})
    loop, reading, release, stopped = asyncio.get_running_loop(), asyncio.Event(), threading.Event(), threading.Event()
    read, check = [], dependencies.raise_if_cancelled

    def _read(path):
        read.append(path)
        loop.call_soon_threadsafe(reading.set)
        release.wait(5)

    def _check(*tokens, **kwargs):
        try:
            check(*tokens, **kwargs)
        except BaseException:
            stopped.set()
            raise

    with (
        patch.object(dependencies, "read_source_tree", _read),
        patch.object(dependencies, "raise_if_cancelled", _check),
    ):
        scan = asyncio.create_task(dependencies._scan_filesystem_imports(tmp_path, {}, [], {}, []))
        await asyncio.wait_for(reading.wait(), 5)
        scan.cancel()
        with pytest.raises(asyncio.CancelledError):
            await scan
        release.set()
        assert await asyncio.to_thread(stopped.wait, 5)
    assert len(read) == 1
