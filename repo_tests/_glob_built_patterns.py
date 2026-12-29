# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The glob patterns a guard builds with an f-string or ``str.format`` (#19353, #15900).

A part resolves when it is a string literal, or a name that only ever holds literals: assigned a
string or a literal tuple, list or set, or the target of a loop or comprehension over one, directly or
through ``sorted(...)``. Names follow Python's scopes. Everything else (a parameter, a call, a dict,
an attribute, an imported name, a container that is changed in place) is unresolved, and the caller
fails on it: a pattern nobody can read is a dependency nobody can cover.

A built pattern is looked at only when its literal text holds a ``*`` and nothing but pathspec
characters. A pattern made by ``+``, ``%`` or ``join``, or one with other characters in its text
(``:(glob)**/{name}``), is not seen. Neither is ``NAME.format(x)``, where the template is held in a
name: only a template written at the call is read.
"""

from __future__ import annotations

import ast
import itertools
import math
import re
from typing import Iterator

_PATHSPEC_TEXT = re.compile(r"[A-Za-z0-9_.*?\[\]/-]*")
_Comprehensions = (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)
_Scopes = (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef, *_Comprehensions)
_SAME_ELEMENTS = frozenset({"sorted", "list", "tuple", "set", "frozenset", "reversed"})
_CHANGES = frozenset({"append", "extend", "insert", "add", "update"})
#: More values than this from one pattern is not a declaration anybody can read.
_MAX_VALUES = 64
_MAX_DEPTH = 8

#: A binding: ``(kind, expression)``. ``"value"`` holds the expression, ``"each"`` one element of it,
#: ``"opaque"`` something this module cannot read.
_Binding = tuple[str, ast.AST | None]


class _Resolver:
    def __init__(self, tree: ast.Module) -> None:
        self.parent = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        self.bindings: dict[ast.AST, dict[str, list[_Binding]]] = {}
        for node in ast.walk(tree):
            self._bind(node)
        for node in ast.walk(tree):  # after every binding, so each change finds the scope that owns the name
            self._mark_changed(node)

    def _mark_changed(self, node: ast.AST) -> None:
        """A container filled or written after its assignment is no longer the literal it was."""
        holder = None
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in _CHANGES:
            holder = node.func.value
        elif isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store):
            holder = node.value
        if isinstance(holder, ast.Name):
            self._add(self._owner(holder), holder.id, "opaque")

    def _scope(self, node: ast.AST) -> ast.AST:
        while True:
            node = self.parent[node]
            if isinstance(node, _Scopes):
                return node

    def _add(self, scope: ast.AST, name: str, kind: str, value: ast.AST | None = None) -> None:
        self.bindings.setdefault(scope, {}).setdefault(name, []).append((kind, value))

    def _bind(self, node: ast.AST) -> None:
        if isinstance(node, ast.arg):
            self._add(self._scope(node), node.arg, "opaque")
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            for name in node.names:
                self._add(self._scope(node), name, "opaque")
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                self._add(self._scope(node), (alias.asname or alias.name).split(".")[0], "opaque")
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            self._add(self._scope(node), node.id, *self._binding_of(node))

    def _binding_of(self, name: ast.Name) -> _Binding:
        statement = self.parent[name]
        if isinstance(statement, ast.Assign) and name in statement.targets:
            return "value", statement.value
        if isinstance(statement, (ast.AnnAssign, ast.NamedExpr)) and statement.target is name and statement.value:
            return "value", statement.value
        if isinstance(statement, (ast.For, ast.AsyncFor, ast.comprehension)) and statement.target is name:
            return "each", statement.iter
        return "opaque", None

    def _owner(self, name: ast.Name) -> ast.AST:
        """The scope whose bindings *name* reads: its own, then outer ones, never an outer class body."""
        scope, first = self._scope(name), True
        while not isinstance(scope, ast.Module):
            if (first or not isinstance(scope, ast.ClassDef)) and name.id in self.bindings.get(scope, {}):
                return scope
            scope, first = self._scope(scope), False
        return scope

    def values(self, node: ast.AST, depth: int = 0) -> list[str] | None:
        """Every string *node* can be, or None when that cannot be read from the source."""
        if depth > _MAX_DEPTH:
            return None
        if isinstance(node, ast.Constant):
            return [node.value] if isinstance(node.value, str) else None
        if isinstance(node, ast.Name):
            return self._named(node, self.values, depth)
        if isinstance(node, ast.FormattedValue):
            plain = node.conversion == -1 and node.format_spec is None
            return self.values(node.value, depth + 1) if plain else None
        if isinstance(node, ast.JoinedStr):
            return self._joined([self.values(part, depth + 1) for part in node.values])
        if isinstance(node, ast.Call):
            return self._formatted(node, depth)
        return None

    def elements(self, node: ast.AST, depth: int = 0) -> list[str] | None:
        """Every string the collection *node* can hold, or None."""
        if depth > _MAX_DEPTH:
            return None
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            parts = [
                self.elements(e.value, depth + 1) if isinstance(e, ast.Starred) else self.values(e, depth + 1)
                for e in node.elts
            ]
            return None if None in parts else [value for part in parts for value in part or []]
        if isinstance(node, ast.Name):
            return self._named(node, self.elements, depth)
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
            return self.values(node.elt, depth + 1)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _SAME_ELEMENTS:
            return self.elements(node.args[0], depth + 1) if len(node.args) == 1 else None
        return None

    def _named(self, name: ast.Name, read, depth: int) -> list[str] | None:
        """What *name* holds: *read* reads an assigned value, and a loop target takes its iterable's elements."""
        found: list[str] = []
        bindings = self.bindings.get(self._owner(name), {}).get(name.id)
        for kind, value in bindings or [("opaque", None)]:
            if value is None or kind == "opaque":
                return None
            got = (self.elements if kind == "each" else read)(value, depth + 1)
            if got is None:
                return None
            found.extend(got)
        return found

    def _joined(self, parts: list[list[str] | None]) -> list[str] | None:
        known = [part for part in parts if part is not None]
        if len(known) != len(parts) or math.prod(len(part) for part in known) > _MAX_VALUES:
            return None
        return ["".join(combo) for combo in itertools.product(*known)]

    def _formatted(self, call: ast.Call, depth: int) -> list[str] | None:
        """``"*.{}".format(ext)``: positional ``{}`` fields only."""
        template = _format_template(call)
        if template is None or call.keywords:
            return None
        texts = template.split("{}")
        if len(texts) != len(call.args) + 1 or any("{" in text or "}" in text for text in texts):
            return None
        parts: list[list[str] | None] = [[texts[0]]]
        for arg, text in zip(call.args, texts[1:]):
            parts += [self.values(arg, depth + 1), [text]]
        return self._joined(parts)


def _format_template(node: ast.AST) -> str | None:
    """The literal ``str`` whose ``.format`` *node* calls, or None."""
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format"):
        return None
    owner = node.func.value
    return owner.value if isinstance(owner, ast.Constant) and isinstance(owner.value, str) else None


def _literal_text(node: ast.AST) -> str | None:
    """The text a built pattern spells itself, without its fields; None when *node* builds nothing."""
    if isinstance(node, ast.JoinedStr):
        return "".join(str(p.value) for p in node.values if isinstance(p, ast.Constant))
    template = _format_template(node)
    return None if template is None else re.sub(r"\{[^{}]*\}", "", template)


def built_patterns(tree: ast.Module) -> Iterator[tuple[ast.AST, list[str] | None]]:
    """``(node, values)`` for every built pattern in *tree*; ``values`` is None when unresolved."""
    resolver = _Resolver(tree)
    for node in ast.walk(tree):
        text = _literal_text(node)
        if text is None or "*" not in text or not _PATHSPEC_TEXT.fullmatch(text):
            continue
        yield node, resolver.values(node)
