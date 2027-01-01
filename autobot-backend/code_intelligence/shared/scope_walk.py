# Copyright 2025-2027 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Walking a syntax tree by function and loop, shared by the code analyzers (#24524)."""

import ast
from dataclasses import dataclass
from typing import Callable, Iterable, Iterator, List, Set, Tuple

from code_intelligence.shared.ast_names import get_call_name

FOR_LOOPS = (ast.For, ast.AsyncFor)
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
_NEW_SCOPES = _FUNCTIONS + (ast.ClassDef,)
_ASSIGNMENTS = (ast.Assign, ast.AugAssign, ast.AnnAssign, ast.NamedExpr)
# Fields of a loop that run once, before the first iteration.
_LOOP_HEADER_FIELDS = frozenset({"target", "iter"})

#: ``(statement, call)`` pairs that follow each other in one block.
Run = List[Tuple[ast.stmt, ast.Call]]


@dataclass(frozen=True)
class NodeContext:
    """A node, the innermost function holding it, and the loops that repeat it."""

    node: ast.AST
    function: ast.AST | None
    loops: Tuple[ast.AST, ...]


def iter_in_context(tree: ast.AST) -> Iterator[NodeContext]:
    """Every node below *tree* with its function and loops; a new function starts with no loops."""
    yield from _descend(tree, None, ())


def _descend(node: ast.AST, function: ast.AST | None, loops: Tuple[ast.AST, ...]) -> Iterator[NodeContext]:
    is_loop = isinstance(node, FOR_LOOPS + (ast.While,))
    for field, value in ast.iter_fields(node):
        inner = loops + (node,) if is_loop and field not in _LOOP_HEADER_FIELDS else loops
        for child in value if isinstance(value, list) else [value]:
            if not isinstance(child, ast.AST):
                continue
            yield NodeContext(child, function, inner)
            if isinstance(child, _NEW_SCOPES):
                yield from _descend(child, child if isinstance(child, _FUNCTIONS) else function, ())
            else:
                yield from _descend(child, function, inner)


def walk_own_scope(node: ast.AST) -> Iterator[ast.AST]:
    """Descendants of *node* in source order, without entering a nested function or class."""
    for child in ast.iter_child_nodes(node):
        yield child
        if not isinstance(child, _NEW_SCOPES):
            yield from walk_own_scope(child)


def read_names(node: ast.AST) -> Set[str]:
    """Every plain name that appears in *node*."""
    return {child.id for child in ast.walk(node) if isinstance(child, ast.Name)}


def bound_names(node: ast.AST) -> Set[str]:
    """Names an assignment or a ``for`` statement gives a value to."""
    if isinstance(node, ast.Assign):
        targets = node.targets
    elif isinstance(node, _ASSIGNMENTS + FOR_LOOPS):
        targets = [node.target]
    else:
        return set()
    return {name for target in targets for name in read_names(target)}


def flowing_names(nodes: Iterable[ast.AST], seeds: Set[str]) -> Set[str]:
    """*seeds* and every name that gets a value computed from them."""
    sources = []
    for node in nodes:
        if isinstance(node, FOR_LOOPS):
            sources.append((node.iter, bound_names(node)))
        elif isinstance(node, _ASSIGNMENTS) and node.value is not None:
            sources.append((node.value, bound_names(node)))
    found = set(seeds)
    grew = True
    while grew:
        grew = False
        for value, targets in sources:
            if not targets <= found and read_names(value) & found:
                found |= targets
                grew = True
    return found


def dotted_name(node: ast.expr) -> str | None:
    """``a.b.c`` for a name or attribute chain, else ``None``."""
    parts: List[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    parts.append(node.id)
    return ".".join(reversed(parts))


def pipeline_names(tree: ast.AST) -> Set[str]:
    """Names bound to the result of a ``.pipeline()`` call, by assignment or ``with``."""
    names: Set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            pairs = [(node.value, target) for target in node.targets]
        elif isinstance(node, ast.withitem):
            pairs = [(node.context_expr, node.optional_vars)]
        else:
            continue
        for value, target in pairs:
            if isinstance(value, ast.Call) and (get_call_name(value) or "").endswith("pipeline"):
                name = dotted_name(target) if target is not None else None
                names.update([name] if name else [])
    return names


def _statement_blocks(tree: ast.AST) -> Iterator[List[ast.stmt]]:
    for node in ast.walk(tree):
        for _, value in ast.iter_fields(node):
            if isinstance(value, list) and value and isinstance(value[0], ast.stmt):
                yield value


def independent_runs(
    tree: ast.AST,
    call_of: Callable[[ast.stmt], ast.Call | None],
    min_length: int,
    conflicts: Callable[[ast.Call, ast.Call], bool] = lambda earlier, later: False,
) -> Iterator[Run]:
    """Runs of neighbouring statements whose calls do not depend on one another.

    *call_of* picks the call a statement consists of, or ``None``. A run ends at
    any other statement, at a call that reads a name the run has bound, and at a
    pair *conflicts* rejects.
    """
    for block in _statement_blocks(tree):
        run: Run = []
        bound: Set[str] = set()
        for statement in [*block, None]:
            call = call_of(statement) if statement is not None else None
            depends = call is not None and (
                bool(read_names(call) & bound) or any(conflicts(earlier, call) for _, earlier in run)
            )
            if call is None or depends:
                if len(run) >= min_length:
                    yield run
                run, bound = [], set()
            if call is not None:
                run.append((statement, call))
                bound |= bound_names(statement)
