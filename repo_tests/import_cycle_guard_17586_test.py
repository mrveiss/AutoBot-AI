# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No module-level import cycle in the backend, SLM backend, shared, tools, scripts or repo_tests (#17586).

``.flake8`` has ignored E402 "for circular import avoidance" and function-local imports have routed
around cycles one site at a time, with nothing ever counting them. This guard counts them, on the
graph ``repo_tests/_import_cycles.py`` builds from the #17583 level-aware resolver, and fails on any
non-trivial strongly connected component that is not in ``BASELINE``.

* **Shrink-only baseline.** Every cycle that was a real import-order hazard (env registry, celery
  pricing task, SLM drift router) and every function-local workaround that could be fixed was fixed
  structurally in #17586. What remains is six package-facade cycles (``pkg/__init__`` imports a child,
  the child imports ``pkg``), counted like any other cycle and baselined against #23095. The baseline
  fails in BOTH directions -- a new cycle, and a stale entry -- and is keyed by the sorted member set,
  so a member change fails too.
* **Reach.** A clean result must not mean "did not look": the population, every tree and the edge
  count carry floors below, set from the 2026-12-13 measurement.
* **Mutation proofs** are the fixture tests: a planted two-module cycle fails, a planted facade cycle
  that is not in the baseline fails, and each edge kind the resolver must see is planted once.
"""

from __future__ import annotations

import functools
import math
from pathlib import Path

import pytest
from repo_tests._import_cycles import (
    ENVS,
    TREES,
    Graph,
    build_graph,
    describe,
    load_analyzer,
    sccs,
)
from repo_tests._paths import repo_root
from repo_tests._reach import declare

from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_FACADE = "package facade: __init__ imports a child that imports the package; fix in #23095"

#: Cycles that are not fixed yet: ``frozenset`` of repo-relative paths -> "reason, issue link".
#: Shrink-only: delete an entry when its cycle is fixed (a stale entry fails), never add one without an issue.
BASELINE: dict[frozenset[str], str] = {
    frozenset(
        {
            "autobot-backend/chat_workflow/__init__.py",
            "autobot-backend/chat_workflow/answer_sources.py",
            "autobot-backend/chat_workflow/attachment_context.py",
            "autobot-backend/chat_workflow/attachment_extract.py",
            "autobot-backend/chat_workflow/attachment_guards.py",
            "autobot-backend/chat_workflow/graph.py",
            "autobot-backend/chat_workflow/graph_parse_feedback.py",
            "autobot-backend/chat_workflow/graph_planner.py",
            "autobot-backend/chat_workflow/invalid_call_abort.py",
            "autobot-backend/chat_workflow/kb_sources.py",
            "autobot-backend/chat_workflow/llm_failover.py",
            "autobot-backend/chat_workflow/manager.py",
            "autobot-backend/chat_workflow/prompt_window.py",
            "autobot-backend/chat_workflow/reply_persistence.py",
            "autobot-backend/chat_workflow/stall_escalation.py",
            "autobot-backend/chat_workflow/step_evidence.py",
            "autobot-backend/chat_workflow/tool_call_args.py",
            "autobot-backend/chat_workflow/tool_call_loop.py",
            "autobot-backend/chat_workflow/tool_dispatch_guards.py",
            "autobot-backend/chat_workflow/tool_handler.py",
        }
    ): _FACADE,
    frozenset(
        {
            "autobot-backend/code_intelligence/__init__.py",
            "autobot-backend/code_intelligence/pattern_analysis/__init__.py",
            "autobot-backend/code_intelligence/pattern_analysis/analyzer.py",
        }
    ): _FACADE,
    frozenset(
        {
            "autobot-slm-backend/api/__init__.py",
            "autobot-slm-backend/api/code_rollback.py",
        }
    ): _FACADE,
    frozenset(
        {
            "autobot-backend/initialization/__init__.py",
            "autobot-backend/initialization/lifespan.py",
        }
    ): _FACADE,
    frozenset(
        {
            "autobot-backend/services/audit/__init__.py",
            "autobot-backend/services/audit/audit.py",
        }
    ): _FACADE,
    frozenset(
        {
            "autobot_shared/redis_management/__init__.py",
            "autobot_shared/redis_management/connection_manager.py",
        }
    ): _FACADE,
}

#: What the sweep must still reach, stated as ratios of the tree it walks so tree growth cannot consume them (#22806).
#: Every tree's graph must hold at least this share of its tracked Python files (measured 2026-12-13: all six at 1.0),
#: and the graphs together at least this many module-level file edges per tracked file (measured 3.28: 29,502 edges
#: over 9,005 population files, summed over both runtimes; 2.45 keeps the old 22,000 floor's strength). A collapsed sweep -- files or edges --
#: fails both; the population-wide floor is the `declare` below.
_MIN_TREE_FRACTION = 0.9
_MIN_EDGES_PER_FILE = 2.45


def _tracked_python(root: Path) -> list[str]:
    try:
        return [p for p in tracked_paths(root, "*.py")]
    except EmptyEnumeration:
        return []


def _population(root: Path) -> list[str]:
    return [p for p in _tracked_python(root) if p.split("/")[0] in TREES]


REACH = declare(
    "import-cycle-population",
    discover=_population,
    what="tracked Python modules in the six measured trees",
    min_fraction=0.9,
    reference=lambda root: len(_tracked_python(root)),
    roots=TREES,
)


def _env_population(env: str, population: list[str]) -> list[str]:
    if env == "slm":
        return [p for p in population if p.split("/")[0] in ("autobot-slm-backend", "autobot_shared")]
    return [p for p in population if p.split("/")[0] != "autobot-slm-backend"]


@functools.lru_cache(maxsize=1)
def _measured() -> dict[str, Graph]:
    root = repo_root()
    tracked = _tracked_python(root)
    population = REACH.examined(root)
    analyzer = load_analyzer(root)
    return {
        env: build_graph(root, tracked, _env_population(env, list(population)), roots, analyzer)
        for env, roots in ENVS.items()
    }


def _findings(graphs: dict[str, Graph]) -> dict[frozenset[str], str]:
    """Hazard SCCs across both runtimes, deduplicated (``autobot_shared`` is in both)."""
    found: dict[frozenset[str], str] = {}
    for graph in graphs.values():
        for component in sccs(graph.edges, graph.nodes):
            found.setdefault(component, describe(graph, component))
    return found


def compare(found: dict[frozenset[str], str], baseline: dict[frozenset[str], str]) -> tuple[list[str], list[str]]:
    """``(new cycles, stale baseline entries)`` -- the two ways the baseline can be wrong."""
    new = [text for key, text in found.items() if key not in baseline]
    stale = [reason for key, reason in baseline.items() if key not in found]
    return new, stale


def _graphed_per_tree(graphs: dict[str, Graph]) -> dict[str, int]:
    counts = {tree: 0 for tree in TREES}
    for path in graphs["backend"].nodes + [n for n in graphs["slm"].nodes if n.startswith("autobot-slm-backend/")]:
        counts[path.split("/")[0]] += 1
    return counts


def test_the_sweep_reaches_every_tree_and_enough_edges() -> None:
    graphs = _measured()
    tracked = _population(repo_root())
    per_tree = {tree: sum(1 for p in tracked if p.split("/")[0] == tree) for tree in TREES}
    short = {
        tree: (n, math.floor(per_tree[tree] * _MIN_TREE_FRACTION))
        for tree, n in _graphed_per_tree(graphs).items()
        if n < math.floor(per_tree[tree] * _MIN_TREE_FRACTION) or not per_tree[tree]
    }
    assert not short, f"files graphed per tree (found, floor): {short} -- the sweep narrowed, not the tree"
    edges = sum(len(t) for g in graphs.values() for t in g.edges.values())
    floor = math.floor(len(tracked) * _MIN_EDGES_PER_FILE)
    assert edges >= floor, f"{edges} module-level file edges; floor {floor} ({_MIN_EDGES_PER_FILE} per tracked file)"


def test_no_module_level_import_cycle_outside_the_baseline() -> None:
    new, _ = compare(_findings(_measured()), BASELINE)
    assert not new, (
        "#17586: new module-level import cycle(s). Move the shared piece to the lower layer or invert the "
        "dependency -- a function-local or lazy import is not a fix:\n  " + "\n  ".join(new)
    )


def test_every_baseline_entry_is_still_a_cycle() -> None:
    _, stale = compare(_findings(_measured()), BASELINE)
    assert not stale, f"#17586: baseline entries that are no longer cycles; delete them: {stale}"


# --- mutation proofs: the engine on planted fixture trees ---------------------------------------


def _plant(tmp_path: Path, files: dict[str, str]) -> Graph:
    for rel, body in files.items():
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
    tracked = sorted(files)
    return build_graph(tmp_path, tracked, tracked, ("",), load_analyzer(repo_root()))


def _cycles(graph: Graph) -> list[frozenset[str]]:
    return sccs(graph.edges, graph.nodes)


def test_a_planted_two_module_cycle_fails_the_guard(tmp_path: Path) -> None:
    graph = _plant(tmp_path, {"a.py": "import b\n", "b.py": "import a\n"})
    found = {c: describe(graph, c) for c in _cycles(graph)}
    new, _ = compare(found, {})
    assert len(new) == 1 and "a.py:1 -> b.py" in new[0]


def test_a_planted_cycle_through_each_import_form_is_found(tmp_path: Path) -> None:
    forms = {
        "relative": ("pkg/__init__.py", "pkg/a.py", "from .b import X\n", "pkg/b.py", "from .a import Y\n"),
        "dot-import": ("pkg/__init__.py", "pkg/a.py", "from . import b\n", "pkg/b.py", "from . import a\n"),
    }
    for label, (init, a, a_src, b, b_src) in forms.items():
        graph = _plant(tmp_path / label, {init: "", a: a_src, b: b_src})
        assert len(_cycles(graph)) == 1, label


def test_a_cycle_visible_only_through_from_package_import_submodule_is_found(tmp_path: Path) -> None:
    graph = _plant(tmp_path, {"top.py": "from p import mod\n", "p/__init__.py": "", "p/mod.py": "import top\n"})
    assert len(_cycles(graph)) == 1


def test_a_name_the_package_binds_itself_adds_no_submodule_edge(tmp_path: Path) -> None:
    """``from pkg import sub`` reads ``pkg.sub`` when ``pkg/__init__`` defines it; ``pkg/sub.py`` never loads."""
    files = {"top.py": "from p import sub\n", "p/sub.py": "import top\n"}
    assert _cycles(_plant(tmp_path / "bound", {**files, "p/__init__.py": "sub = 1\n"})) == []
    assert len(_cycles(_plant(tmp_path / "loaded", {**files, "p/__init__.py": ""}))) == 1


@pytest.mark.parametrize(
    "init",
    [
        "try:\n    sub = 1\nexcept ImportError:\n    pass\n",
        "import os\nif os.environ.get('X'):\n    sub = 1\n",
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from p import sub\n",
        "sub.attr = 1\n",
        "d = {}\nd[sub] = 1\n",
    ],
)
def test_a_name_bound_only_conditionally_or_by_attribute_still_loads_the_submodule(tmp_path: Path, init: str) -> None:
    """A conditional or type-only binding, or ``sub`` only read as a target's base or index, leaves it unbound."""
    files = {"top.py": "from p import sub\n", "p/sub.py": "import top\n", "p/__init__.py": init}
    assert len(_cycles(_plant(tmp_path, files))) == 1


def test_a_planted_facade_cycle_that_is_not_in_the_baseline_fails_the_guard(tmp_path: Path) -> None:
    graph = _plant(
        tmp_path,
        {
            "pkg/__init__.py": "from pkg.graph import run\n",
            "pkg/graph.py": "from pkg import limits\n\nrun = 1\n",
            "pkg/limits.py": "X = 1\n",
        },
    )
    found = {c: describe(graph, c) for c in _cycles(graph)}
    new, _ = compare(found, BASELINE)
    assert len(found) == 1 and len(new) == 1


def test_function_local_and_type_checking_imports_are_not_module_level_edges(tmp_path: Path) -> None:
    graph = _plant(
        tmp_path,
        {
            "a.py": "def f():\n    import b\n",
            "b.py": "from typing import TYPE_CHECKING\n\nif TYPE_CHECKING:\n    import a\n",
        },
    )
    assert graph.edges == {} and _cycles(graph) == []


def test_a_stale_baseline_entry_fails_the_guard() -> None:
    new, stale = compare({}, {frozenset({"a.py", "b.py"}): "reason, #1"})
    assert new == [] and stale == ["reason, #1"]


def test_a_cycle_missing_from_the_baseline_is_new() -> None:
    new, stale = compare({frozenset({"a.py", "b.py"}): "2 modules"}, {})
    assert new == ["2 modules"] and stale == []
