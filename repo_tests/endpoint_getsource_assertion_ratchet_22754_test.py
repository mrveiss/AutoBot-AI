# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No new test asserts on an endpoint by reading its source text (#22754).

**What is counted.** In every tracked backend test file (``*_test.py``, ``test_*.py`` or under
``tests/``) the ``inspect.getsource(X)`` calls whose argument ``X`` resolves, through the
file's own imports, to a router module: ``api.*`` or ``routers.*`` (``from api import m``,
``from api.m import h``, ``import api.m [as a]``, at any nesting depth). A source-string
assertion on a handler passes while the route is broken and fails on a harmless rename; the
replacement is a ``TestClient`` behaviour test of the error contract (status code, error
envelope, success shape).

**The boundary.** Tests that read the source of anything else -- a helper, a script, a
generated file -- are not counted: 46 test files repo-wide use ``inspect.getsource`` for
that legitimately, so this is a down-only count scoped to router modules, not a blanket ban.
``api_endpoint_migrations_test.py`` holds nearly the whole count; each batch of #22754 lowers
``BASELINE`` and the file leaves the count when its last assertion is converted.

``getsource`` itself is resolved through the file's imports too: ``import inspect as i`` with ``i.getsource(...)``
and ``from inspect import getsource as gs`` with ``gs(...)`` count, as do the literal ``inspect.getsource`` and
``getsource`` spellings.

**Not detected.** An argument reached through an alias of an alias or built dynamically
(``getattr(mod, name)``); ``from api import *``. The control tests below pin what is seen.
"""

from __future__ import annotations

import ast
from pathlib import Path

from autobot_shared.testfile_names import is_test_filename

from repo_tests._paths import repo_root
from repo_tests._ratchet_base import base_file_present, base_table, raised_entries
from repo_tests._reach import declare

from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_ROOTS = ("autobot-backend", "autobot-slm-backend")
_ROUTER_PACKAGES = frozenset({"api", "routers"})

#: Per-file router-handler ``getsource`` assertions on this tree; down-only (#22754). A new file or a rise fails,
#: and a fall must lower its entry here, so one removal cannot pay for one addition elsewhere.
BASELINE: dict[str, int] = {
    "autobot-backend/api/api_endpoint_migrations_test.py": 1747,
    "autobot-backend/api/codebase_analytics/endpoints/duplicates_source_resolution_17982_test.py": 1,
    "autobot-backend/api/developer_test.py": 10,
    "autobot-backend/api/embeddings_switch_19379_test.py": 1,
    "autobot-backend/api/long_running_operations_17017_test.py": 2,
    "autobot-backend/api/memory_lifecycle_test.py": 1,
    "autobot-backend/api/multimodal_persistence_test.py": 1,
    "autobot-backend/api/session_delete_legacy_transcript_18293_test.py": 2,
    "autobot-backend/integrations/egress_policy_integrations_17576_test.py": 1,
    "autobot-backend/services/kb_wipe_request_21048_test.py": 1,
    "autobot-slm-backend/tests/api/test_memory_lifecycle_proxy_12632_test.py": 1,
    "autobot-slm-backend/tests/api/test_sync_status_outdated_signal.py": 1,
    "autobot-slm-backend/tests/api/test_worker_component_resolve_12450.py": 1,
}


def _is_test_file(rel: str) -> bool:
    """A ``.py`` test by name, or under ``tests/``; ``conftest.py`` outside ``tests/`` stays out of the 3289."""
    if not rel.endswith(".py"):
        return False
    return is_test_filename(rel, include_js=False, include_conftest=False) or "/tests/" in rel


def _router_names(tree: ast.AST) -> set[str]:
    """Local names the file binds to a router module or to something imported from one."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            if node.module.split(".")[0] in _ROUTER_PACKAGES:
                names.update((a.asname or a.name) for a in node.names if a.name != "*")
        elif isinstance(node, ast.Import):
            names.update(
                (a.asname or a.name.split(".")[0]) for a in node.names if a.name.split(".")[0] in _ROUTER_PACKAGES
            )
    return names


def _root_name(node: ast.AST) -> str | None:
    """The leftmost name of ``a.b.c``, or of ``a(...)``'s callee; None for anything else."""
    while isinstance(node, (ast.Attribute, ast.Call)):
        node = node.value if isinstance(node, ast.Attribute) else node.func
    return node.id if isinstance(node, ast.Name) else None


def _getsource_names(tree: ast.AST) -> tuple[set[str], set[str]]:
    """Local names bound to the ``inspect`` module and to ``inspect.getsource``, plus the literal spellings."""
    modules, functions = {"inspect"}, {"getsource"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(a.asname for a in node.names if a.name == "inspect" and a.asname)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module == "inspect":
            functions.update(a.asname for a in node.names if a.name == "getsource" and a.asname)
    return modules, functions


def _is_getsource(call: ast.Call, modules: set[str], functions: set[str]) -> bool:
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr == "getsource" and isinstance(func.value, ast.Name) and func.value.id in modules
    return isinstance(func, ast.Name) and func.id in functions


def count_router_getsource(source: str) -> int:
    """How many ``inspect.getsource(<router handler>)`` calls *source* makes."""
    tree = parse_cache.parse(source)
    routers = _router_names(tree)
    if not routers:
        return 0
    modules, functions = _getsource_names(tree)
    return sum(
        1
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and _is_getsource(node, modules, functions)
        and node.args
        and _root_name(node.args[0]) in routers
    )


def _population(root: Path) -> list[str]:
    try:
        return [rel for rel in tracked_paths(root, *_ROOTS) if _is_test_file(rel)]
    except EmptyEnumeration:
        return []


def measure(root: Path) -> dict[str, int]:
    """Per-file count of router-handler ``getsource`` assertions, files with none omitted."""
    found: dict[str, int] = {}
    for rel in _population(root):
        text = (root / rel).read_text(encoding="utf-8", errors="replace")
        if "getsource" not in text:
            continue
        try:
            count = count_router_getsource(text)
        except SyntaxError:
            continue
        if count:
            found[rel] = count
    return found


#: Backend test files this scan reads (3289 measured). A declaration new in this PR has no base declaration to compute
#: a floor from, so it pins ``floor=`` mid-window (3289 - 200 // 2) until it lands; the pin can go after merge (#19676).
_FLOOR = 3189

# The scan must reach the population, or a moved folder reads as a clean 0.
REACH = declare(
    "endpoint-getsource-assertion-scan",
    discover=_population,
    growth=200,
    floor=_FLOOR,
    what="backend test files",
    roots=_ROOTS,
)


class TestTheDetectorWorksBeforeItsOutputIsRead:
    def test_it_counts_a_getsource_of_a_router_handler_imported_from_a_module(self) -> None:
        text = (
            "import inspect\n"
            "class T:\n"
            "    def test_x(self):\n"
            "        from api import development_speedup\n"
            "        source = inspect.getsource(development_speedup.analyze_codebase_endpoint)\n"
            '        assert "@with_error_handling" in source\n'
        )
        assert count_router_getsource(text) == 1

    def test_it_counts_a_directly_imported_handler_and_an_aliased_module(self) -> None:
        text = (
            "import inspect\nimport api.files as files_api\nfrom routers.x import handler as h\n"
            "a = inspect.getsource(files_api.list_files)\nb = inspect.getsource(h)\n"
        )
        assert count_router_getsource(text) == 2

    def test_it_counts_getsource_reached_through_an_alias_of_inspect_or_of_getsource(self) -> None:
        module_alias = "import inspect as ins\nfrom api import routes\nx = ins.getsource(routes.handler)\n"
        function_alias = "from inspect import getsource as gs\nfrom api import routes\nx = gs(routes.handler)\n"
        assert count_router_getsource(module_alias) == 1
        assert count_router_getsource(function_alias) == 1

    def test_an_unrelated_alias_named_like_inspect_is_not_counted(self) -> None:
        text = "import inspect as ins\nimport other as o\nfrom api import routes\nx = o.getsource(routes.handler)\n"
        assert count_router_getsource(text) == 0

    def test_it_does_not_count_the_source_of_a_helper_or_a_script(self) -> None:
        text = (
            "import inspect\nfrom autobot_shared import helper\nimport scripts.tool as tool\n"
            "a = inspect.getsource(helper.run)\nb = inspect.getsource(tool)\nc = inspect.getsource(len)\n"
        )
        assert count_router_getsource(text) == 0

    def test_a_file_without_a_router_import_counts_nothing(self) -> None:
        assert count_router_getsource("import inspect\nsource = inspect.getsource(thing)\n") == 0


def violations(now: dict[str, int], baseline: dict[str, int]) -> list[str]:
    """What is wrong with the measured per-file counts against *baseline*; empty when exact."""
    problems = [
        f"{rel}: {count} getsource assertions on router handlers, baseline allows {baseline.get(rel, 0)} (#22754). "
        "Assert the endpoint's behaviour with TestClient (status, error envelope, shape)."
        for rel, count in sorted(now.items())
        if count > baseline.get(rel, 0)
    ]
    problems += [
        f"{rel}: no getsource assertions left, baseline still has an entry: delete it (#22754)."
        for rel in sorted(baseline)
        if rel not in now
    ]
    problems += [
        f"{rel}: {count} getsource assertions, baseline says {baseline[rel]}: lower its BASELINE entry (#22754)."
        for rel, count in sorted(now.items())
        if count < baseline.get(rel, 0)
    ]
    return problems


def test_the_baseline_check_fails_on_a_planted_assertion() -> None:
    assert violations({"a": 4}, {"a": 3})  # over the baseline
    assert violations({"a": 2}, {"a": 3})  # under: lower it
    assert violations({"b": 1}, {"a": 1})  # one removed, one added elsewhere: both reported
    assert not violations({"a": 3}, {"a": 3})


def test_an_entry_whose_count_fell_to_zero_is_stale_and_must_be_deleted() -> None:
    assert violations({}, {"a": 1})  # the last site is gone: delete the entry
    assert violations({}, {"a": 0})  # a zero entry is never kept
    assert violations({"b": 1}, {"a": 0, "b": 1})
    assert not violations({}, {})


def test_tests_do_not_assert_on_endpoints_by_reading_their_source() -> None:
    root = repo_root()
    for rel in _ROOTS:
        assert (root / rel).is_dir(), f"{rel} has moved; this guard reads it by path"
    assert not violations(measure(root), BASELINE)


def test_the_baseline_was_not_raised_against_the_base() -> None:
    this = ("repo_tests/endpoint_getsource_assertion_ratchet_22754_test.py",)
    if not base_file_present(repo_root(), this):
        return  # the guard is new at this base; nothing to compare against yet
    raised = raised_entries(BASELINE, base_table(repo_root(), this, "BASELINE"))
    assert not raised, f"BASELINE rose against the base (#22754); it only goes down: {raised}"
