# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Module-level import cycles over the six measured trees (#17586).

The engine behind ``import_cycle_guard_17586_test``. It builds NO resolver of its own: every
edge comes from ``ComponentDependencyAnalyzer.extract_module_dependencies`` (the #17583 level-aware
resolver, with ``known_modules`` so ``from pkg import sub`` yields ``pkg.sub``), called once per
module-level import statement so the statement's scope and line stay known.

What counts, and what does not
------------------------------
* Counted: imports that execute when the module is imported -- top level, inside ``if``/``try``/
  ``with``/loop bodies and class bodies, ``try: import x / except ImportError`` included.
* Not counted: imports inside a function (run at call time) and under ``if TYPE_CHECKING:``.
  The function-local figure is recorded in ``docs/developer/IMPORT_CYCLES.md``, not asserted.
* Not counted: the ancestor packages an import executes. ``import p.child`` also runs ``p/__init__``,
  but the graph records only the edge to the imported module. The ordering hazard (``a`` does
  ``from p.child import X`` and ``p/__init__`` does ``from a import Y``, so ``Y`` is read from a
  half-initialised ``a``) is out of this guard's scope. Recording ancestor edges would make every
  ``from pkg.sub import x`` inside a facade package a cycle through ``pkg/__init__``, which is
  the facade population #23095 tracks. #23095 adds ancestor edges once those facades are fixed,
  so only the real ordering cycles remain to count.
* No facade exemption: a child importing its own package's ``__init__`` (``from pkg import sub``
  where ``pkg/__init__`` imports the child) is an edge like any other and counts as a cycle (owner
  decision, #17586); the known ones are baselined against #23095.

Roots, per runtime (``pytest.ini`` ``pythonpath`` and the Dockerfiles' ``PYTHONPATH``): the backend
env resolves against the repo root, ``autobot-backend``, ``autobot_shared`` and the pytest extras;
the SLM env against the repo root, ``autobot-slm-backend`` and ``autobot_shared``. The two trees
share top-level names (``api``, ``services``, ...), so they are never merged into one namespace.
"""

from __future__ import annotations

import ast
import collections
import importlib.util
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Sequence

from autobot_shared.code_graph import module_path_from_rel_path
from tools.lint import _parse_cache as parse_cache

TREES = ("autobot-backend", "autobot-slm-backend", "autobot_shared", "tools", "scripts", "repo_tests")
_OWN_ROOTS = ("autobot-backend", "autobot-slm-backend")
BACKEND_ROOTS = (
    "",
    "autobot-backend",
    "autobot_shared",
    "pipeline-scripts",
    ".claude/skills/claims-audit",
    "libs/autobot-sdk-python",
)
SLM_ROOTS = ("", "autobot-slm-backend", "autobot_shared")
ENVS = {"backend": BACKEND_ROOTS, "slm": SLM_ROOTS}
_ANALYZER = "autobot-backend/code_analysis/src/architectural_analysis/dependency_analyzer.py"


def load_analyzer(repo: Path):
    """The real ``ComponentDependencyAnalyzer``, loaded by path: ``code_analysis`` is not importable from here."""
    spec = importlib.util.spec_from_file_location("_import_cycle_dependency_analyzer", repo / _ANALYZER)
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module.ComponentDependencyAnalyzer()


def _is_type_checking(test: ast.expr) -> bool:
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def module_level_imports(body: Iterable[ast.stmt]) -> list[ast.stmt]:
    """Import statements that run at import time: not in a function, not under ``TYPE_CHECKING``."""
    found: list[ast.stmt] = []
    for node in body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            found.append(node)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        elif isinstance(node, ast.If) and _is_type_checking(node.test):
            found += module_level_imports(node.orelse)
        elif isinstance(node, ast.If) and isinstance(node.test, ast.UnaryOp) and _is_type_checking(node.test.operand):
            found += module_level_imports(node.body)
        else:
            for field_name in ("body", "orelse", "finalbody"):
                found += module_level_imports(getattr(node, field_name, None) or [])
            for part in [*(getattr(node, "handlers", None) or []), *(getattr(node, "cases", None) or [])]:
                found += module_level_imports(part.body)
    return found


def _own_root(rel: str) -> str:
    top = rel.split("/")[0]
    return top if top in _OWN_ROOTS else ""


def _join(root: str, path: str) -> str:
    return f"{root}/{path}" if root else path


def _module_name(rel: str, root: str) -> str:
    return module_path_from_rel_path(rel[len(root) + 1 :] if root else rel)


@dataclass
class Graph:
    """One runtime's module-level import graph."""

    nodes: list[str]
    edges: dict[str, set[str]] = field(default_factory=lambda: collections.defaultdict(set))
    lines: dict[tuple[str, str], int] = field(default_factory=dict)
    unresolved: int = 0


class Resolver:
    """Dotted name -> tracked file, against one runtime's roots (package beats module, as in Python)."""

    def __init__(self, tracked: Iterable[str], roots: Sequence[str]) -> None:
        self.tracked = set(tracked)
        self.roots = roots
        self.known: set[str] = set()
        for rel in self.tracked:
            for root in roots:
                if not root or rel.startswith(root + "/"):
                    self.known.add(_module_name(rel, root).removesuffix(".__init__"))

    def find(self, dotted: str, first: str | None = None) -> str | None:
        path = dotted.replace(".", "/")
        for root in ([first] if first is not None else []) + list(self.roots):
            for candidate in (_join(root, path + "/__init__.py"), _join(root, path + ".py")):
                if candidate in self.tracked:
                    return candidate
        return None

    def resolve(self, dotted: str, first: str | None) -> str | None:
        """The file for *dotted*, or for its longest module prefix (``from pkg import attr`` -> ``pkg``)."""
        parts = dotted.split(".")
        while parts:
            hit = self.find(".".join(parts), first)
            if hit:
                return hit
            parts = parts[:-1]
        return None


def _bound_names(body: Iterable[ast.stmt]) -> set[str]:
    """Names a module binds unconditionally at import time: top-level def/class/assignment/import alias.

    A binding under ``if``/``try``/``with``/a loop may not run, and then Python loads ``pkg/sub.py``,
    so only straight-line module-body statements count; only ``Store`` names are bindings.
    """
    names: set[str] = set()
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update((a.asname or a.name.split(".")[0]) for a in node.names)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names.update(_stored_names(targets))
    return names


def _stored_names(targets: Iterable[ast.expr]) -> set[str]:
    """Plain names an assignment binds (``a = ``, ``a, b = ``), never ``a.x = `` or ``d[a] = ``."""
    names: set[str] = set()
    for target in targets:
        if isinstance(target, ast.Name):
            names.add(target.id)
        elif isinstance(target, (ast.Tuple, ast.List)):
            names |= _stored_names(target.elts)
        elif isinstance(target, ast.Starred):
            names |= _stored_names([target.value])
    return names


def package_bindings(repo: Path, resolver: Resolver) -> dict[str, set[str]]:
    """Package dotted name -> names its ``__init__`` binds itself, so ``from pkg import name`` loads no submodule."""
    bindings: dict[str, set[str]] = {}
    for rel in resolver.tracked:
        if not rel.endswith("/__init__.py"):
            continue
        for root in resolver.roots:
            if not root or rel.startswith(root + "/"):
                tree = parse_cache.parse((repo / rel).read_text(encoding="utf-8"))
                name = _module_name(rel, root).removesuffix(".__init__")
                bindings.setdefault(name, set()).update(_bound_names(tree.body))
    return bindings


def build_import_graph(
    repo: Path, tracked: Sequence[str], population: Sequence[str], roots: Sequence[str], analyzer
) -> Graph:
    """The module-level graph of *population* resolved against *roots* (files read from *repo*)."""
    resolver = Resolver(tracked, roots)
    bindings = package_bindings(repo, resolver)
    graph = Graph(nodes=sorted(population))
    for rel in graph.nodes:
        own = _own_root(rel)
        tree = parse_cache.parse((repo / rel).read_text(encoding="utf-8"))
        module_path = _module_name(rel, own)
        for node in module_level_imports(tree.body):
            wrapped = ast.Module(body=[node], type_ignores=[])
            relative = isinstance(node, ast.ImportFrom) and node.level > 0
            for target in analyzer.extract_module_dependencies(wrapped, module_path, resolver.known, bindings):
                dst = resolver.resolve(target, own if relative else None)
                if dst is None:
                    graph.unresolved += 1
                elif dst != rel:
                    graph.edges[rel].add(dst)
                    graph.lines.setdefault((rel, dst), node.lineno)
    return graph


def sccs(edges: dict[str, set[str]], nodes: Iterable[str]) -> list[frozenset[str]]:
    """Non-trivial strongly connected components (Tarjan, iterative: the backend graph is deep)."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    found: list[frozenset[str]] = []
    for start in nodes:
        if start in index:
            continue
        index[start] = low[start] = len(index)
        stack.append(start)
        on_stack.add(start)
        work = [(start, iter(sorted(edges.get(start, ()))))]
        while work:
            vertex, children = work[-1]
            for child in children:
                if child not in index:
                    index[child] = low[child] = len(index)
                    stack.append(child)
                    on_stack.add(child)
                    work.append((child, iter(sorted(edges.get(child, ())))))
                    break
                if child in on_stack:
                    low[vertex] = min(low[vertex], index[child])
            else:
                work.pop()
                if work:
                    low[work[-1][0]] = min(low[work[-1][0]], low[vertex])
                if low[vertex] == index[vertex]:
                    component = _pop_component(stack, on_stack, vertex)
                    if len(component) > 1:
                        found.append(frozenset(component))
    return found


def _pop_component(stack: list[str], on_stack: set[str], root: str) -> list[str]:
    component = []
    while True:
        member = stack.pop()
        on_stack.discard(member)
        component.append(member)
        if member == root:
            return component


def shortest_cycle(edges: dict[str, set[str]], component: frozenset[str]) -> list[str]:
    """The shortest import cycle inside *component*, as ``[a, b, ..., a]``."""
    best: list[str] = []
    for start in sorted(component):
        previous: dict[str, str | None] = {start: None}
        queue = collections.deque([start])
        closing = None
        while queue and closing is None:
            current = queue.popleft()
            for child in sorted(edges.get(current, ())):
                if child == start:
                    closing = current
                    break
                if child in component and child not in previous:
                    previous[child] = current
                    queue.append(child)
        if closing is not None:
            path: list[str] = []
            node: str | None = closing
            while node is not None:
                path.append(node)
                node = previous[node]
            cycle = [*reversed(path), start]
            if not best or len(cycle) < len(best):
                best = cycle
    return best


def describe_cycle(graph: Graph, component: frozenset[str]) -> str:
    """One readable cycle through *component*, a ``file:line`` per edge."""
    cycle = shortest_cycle(graph.edges, component)
    steps = [f"{a}:{graph.lines.get((a, b), '?')} -> {b}" for a, b in zip(cycle, cycle[1:])]
    return f"{len(component)} modules; shortest cycle: " + " ; ".join(steps)
