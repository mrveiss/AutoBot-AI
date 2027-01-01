# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Reading a source tree's imports, and the loops among them (#24473).

Built for every Python file of a source, so each file is parsed once, only its statements are
visited (an import is never inside an expression), and the loop search is bounded.
"""

import ast
from pathlib import Path
from typing import Dict, Iterator, List, Set, Tuple

from autobot_shared.logging_manager import get_logger
from autobot_shared.status_enums import Severity

logger = get_logger(__name__)

# Edges the loop search may follow before it stops and says its count is a lower bound.
_LOOP_SEARCH_STEPS = 1_000_000
_STATEMENT_FIELDS = ("body", "orelse", "finalbody", "handlers", "cases")


def read_source_tree(py_file: Path) -> ast.Module | None:
    """The parsed file, or ``None`` when it cannot be read or parsed. Blocking: call it in a thread."""
    try:
        content = py_file.read_text(encoding="utf-8")
        if "import" not in content:
            return ast.Module(body=[], type_ignores=[])
        return ast.parse(content)
    except (OSError, SyntaxError, ValueError, RecursionError) as exc:
        logger.debug("Could not read or parse %s: %s", py_file, exc)
        return None


def _guards_type_checking(node: ast.AST) -> bool:
    if not isinstance(node, ast.If):
        return False
    test = node.test
    return getattr(test, "id", None) == "TYPE_CHECKING" or getattr(test, "attr", None) == "TYPE_CHECKING"


def iter_import_statements(tree: ast.AST) -> Iterator[Tuple[ast.Import | ast.ImportFrom, bool]]:
    """Every import of *tree*, with whether it runs when the module is loaded.

    It does not when it sits in a function body or under ``TYPE_CHECKING`` (#1197, #1210).
    """
    pending: List[Tuple[ast.AST, bool]] = [(tree, True)]
    while pending:
        node, at_load = pending.pop()
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            yield node, at_load
            continue
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) or _guards_type_checking(node):
            at_load = False
        for field in _STATEMENT_FIELDS:
            pending.extend((child, at_load) for child in getattr(node, field, ()))


def _take_component(stack: List[str], on_stack: Set[str], head: str) -> Set[str]:
    component: Set[str] = set()
    while head not in component:
        member = stack.pop()
        on_stack.discard(member)
        component.add(member)
    return component


def _looping_components(graph: Dict[str, Set[str]]) -> List[Set[str]]:
    """Strongly connected components of two nodes or more (Tarjan, iterative: a source graph is deep)."""
    index, low, stack, on_stack, found = {}, {}, [], set(), []

    def _enter(node: str) -> Tuple[str, Iterator[str]]:
        index[node] = low[node] = len(index)
        stack.append(node)
        on_stack.add(node)
        return node, iter(graph.get(node, ()))

    for start in graph:
        work = [] if start in index else [_enter(start)]
        while work:
            node, children = work[-1]
            child = next((c for c in children if c not in index or c in on_stack), None)
            if child is None:
                work.pop()
                if work:
                    low[work[-1][0]] = min(low[work[-1][0]], low[node])
                if low[node] == index[node]:
                    component = _take_component(stack, on_stack, node)
                    if len(component) > 1:
                        found.append(component)
            elif child not in index:
                work.append(_enter(child))
            else:
                low[node] = min(low[node], index[child])
    return found


def _loop_entry(path: List[str]) -> Dict:
    severity = Severity.HIGH if len(path) <= 2 else Severity.MEDIUM if len(path) <= 4 else Severity.LOW
    closed = path + path[:1]
    return {"cycle": closed, "modules": closed, "length": len(path), "severity": severity.value}


def find_import_loops(
    graph: Dict[str, Set[str]], max_depth: int = 5, steps: int = _LOOP_SEARCH_STEPS
) -> Tuple[List[Dict], bool]:
    """Every loop of at most ``max_depth + 1`` files, shortest first, and whether the search finished.

    Each loop is walked once, from its lowest node, and only inside that node's component.
    """
    paths: List[List[str]] = []
    for component in _looping_components(graph):
        for start in sorted(component):
            pending = [[start]]
            while pending and steps > 0:
                path = pending.pop()
                neighbours = graph.get(path[-1], ())
                steps -= len(neighbours)
                for neighbour in neighbours:
                    if neighbour == start and len(path) > 1:
                        paths.append(path)
                    elif len(path) <= max_depth and neighbour > start and neighbour in component:
                        if neighbour not in path:
                            pending.append(path + [neighbour])
    return [_loop_entry(p) for p in sorted(paths, key=lambda p: (len(p), p))], steps > 0
