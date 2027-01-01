# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The parsed module the concept readers of ``_persisted_concepts`` share (#17450)."""

from __future__ import annotations

import ast
import functools
from typing import Iterator

_Functions = (ast.FunctionDef, ast.AsyncFunctionDef)


def _last_name(node: ast.AST | None) -> str:
    """``c`` for ``a.b.c`` or ``c``; empty for anything else."""
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else ""


def _assignments(nodes: Iterator[ast.AST]) -> Iterator[tuple[ast.expr, ast.expr]]:
    """``(target, value)`` of every binding among *nodes*."""
    for node in nodes:
        if isinstance(node, ast.Assign):
            yield from ((target, node.value) for target in node.targets)
        elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
            yield node.target, node.value
        elif isinstance(node, ast.withitem) and node.optional_vars is not None:
            yield node.optional_vars, node.context_expr


class _Module:
    """One parsed module. A node's children are read once; every walk and every reader reuses them."""

    def __init__(self, tree: ast.Module) -> None:
        self.tree = tree
        self._children: dict[ast.AST, list[ast.AST]] = {}
        self.nodes = self.walk(tree)
        self.classes = [n for n in self.nodes if isinstance(n, ast.ClassDef)]

    def children(self, node: ast.AST) -> list[ast.AST]:
        found = self._children.get(node)
        if found is None:
            found = self._children[node] = []
            for name in node._fields:  # ast.iter_child_nodes, without a generator per node
                value = getattr(node, name, None)
                if isinstance(value, ast.AST):
                    found.append(value)
                elif isinstance(value, list):
                    found.extend(item for item in value if isinstance(item, ast.AST))
        return found

    def walk(self, root: ast.AST) -> list[ast.AST]:
        """``ast.walk(root)``, in its order: the list grows while it is read."""
        found = [root]
        for node in found:
            found.extend(self.children(node))
        return found

    def _defined(self, tree: ast.AST, prefix: str) -> Iterator[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]]:
        """``(qualified name, node)`` of every function in *tree*."""
        for node in self.children(tree):
            if isinstance(node, (*_Functions, ast.ClassDef)):
                name = f"{prefix}{node.name}"
                if not isinstance(node, ast.ClassDef):
                    yield name, node
                yield from self._defined(node, f"{name}.")
            elif isinstance(node, (ast.stmt, ast.excepthandler, ast.match_case)):  # only statements hold a def
                yield from self._defined(node, prefix)

    @property
    def outermost(self) -> list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef, list[ast.AST]]]:
        """Functions not written inside another one: each write below them is read once, there."""
        names = {name for name, _, _ in self.functions}
        return [f for f in self.functions if not any(f[0].startswith(f"{other}.") for other in names)]

    @functools.cached_property
    def functions(self) -> list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef, list[ast.AST]]]:
        return [(name, node, self.walk(node)) for name, node in self._defined(self.tree, "")]
