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
from typing import Iterable, Iterator

_PATHSPEC_TEXT = re.compile(r"[A-Za-z0-9_.*?\[\]/-]*")
_Comprehensions = (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)
_Scopes = (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef, *_Comprehensions)
#: Nodes that bind a name held as text, not as an ``ast.Name``.
_NamedByText = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.ExceptHandler, ast.MatchAs, ast.MatchStar)
_SAME_ELEMENTS = frozenset({"sorted", "list", "tuple", "set", "frozenset", "reversed"})
_CHANGES = frozenset({"append", "extend", "insert", "add", "update", "symmetric_difference_update"})
#: More values than this from one pattern is not a declaration anybody can read.
_MAX_VALUES = 64
_MAX_DEPTH = 8

#: A binding: ``(kind, expression)``. ``"value"`` holds the expression, ``"each"`` one element of it,
#: ``"opaque"`` something this module cannot read.
_Binding = tuple[str, ast.AST | None]


def _gathered(parts: Iterable[list[str] | None]) -> list[str] | None:
    """*parts* in one list, or None at the first that is unreadable or takes it past the limit (#17450).

    *parts* is read one at a time, so nothing after that one is expanded.
    """
    found: list[str] = []
    for part in parts:
        if part is None or len(found) + len(part) > _MAX_VALUES:
            return None
        found.extend(part)
    return found


def _bound_above(scope: ast.ClassDef, name: ast.Name) -> bool:
    """Whether a statement of the class body itself has bound *name* by the time it is read (#17450).

    Until then the name means the one further out. A binding under ``if`` or ``try`` is not certain.
    """
    here = (name.lineno, name.col_offset)
    for statement in scope.body:
        if isinstance(statement, (ast.Assign, ast.AnnAssign)) and statement.value is not None:
            targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
            end = (statement.end_lineno, statement.end_col_offset)
        elif isinstance(statement, ast.For):
            targets, end = [statement.target], (statement.iter.end_lineno, statement.iter.end_col_offset)
            if here > (statement.end_lineno, statement.end_col_offset):
                continue  # after the loop the name may never have been bound
        else:
            continue
        if end <= here and any(isinstance(t, ast.Name) and t.id == name.id for t in targets):
            return True
    return False


def _evaluated_outside(tree: ast.Module) -> set[ast.AST]:
    """Expressions Python evaluates in the scope around the one they are written in."""
    outside: set[ast.AST] = set()
    for node in ast.walk(tree):
        if isinstance(node, _Comprehensions):
            outside.add(node.generators[0].iter)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            outside.update(d for d in (*node.args.defaults, *node.args.kw_defaults) if d is not None)
            outside.update(getattr(node, "decorator_list", []))
        elif isinstance(node, ast.ClassDef):
            outside.update([*node.bases, *node.keywords, *node.decorator_list])
    return outside


class _Resolver:
    def __init__(self, tree: ast.Module) -> None:
        self.parent = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        self.outside = _evaluated_outside(tree)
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
        elif isinstance(node, ast.AugAssign):
            holder = node.target
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            self._spoil_outer(node)
        if isinstance(holder, ast.Name):
            self._spoil(holder, set())

    def _spoil(self, name: ast.Name, seen: set[tuple[ast.AST, str]]) -> None:
        """Mark *name* unreadable, and every name it is another name for."""
        owner = self._owner(name)
        if (owner, name.id) in seen:
            return
        seen.add((owner, name.id))
        bound = self.bindings.get(owner, {}).get(name.id, [])
        aliased = [value for kind, value in bound if kind == "value" and isinstance(value, ast.Name)]
        self._add(owner, name.id, "opaque")
        for source in aliased:
            self._spoil(source, seen)

    def _spoil_outer(self, declaration: ast.Global | ast.Nonlocal) -> None:
        """A ``global`` or ``nonlocal`` name can be written from here into a scope further out."""
        scope = self._scope(declaration)
        while not isinstance(scope, ast.Module):
            scope = self._scope(scope)
            for name in declaration.names:
                if isinstance(scope, ast.Module) or name in self.bindings.get(scope, {}):
                    self._add(scope, name, "opaque")

    def _scope(self, node: ast.AST) -> ast.AST:
        """The scope *node* is evaluated in."""
        skip = False
        while True:
            skip = skip or node in self.outside
            node = self.parent[node]
            if isinstance(node, _Scopes):
                if not skip:
                    return node
                skip = False

    def _bound_scope(self, name: ast.Name) -> ast.AST:
        """Where a stored *name* lives: ``:=`` inside a comprehension binds in the scope around it."""
        scope = self._scope(name)
        if isinstance(self.parent[name], ast.NamedExpr):
            while isinstance(scope, _Comprehensions):
                scope = self._scope(scope)
        return scope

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
            self._add(self._bound_scope(node), node.id, *self._binding_of(node))
        elif isinstance(node, _NamedByText) and node.name:
            self._add(self._scope(node), node.name, "opaque")
        elif isinstance(node, ast.MatchMapping) and node.rest:
            self._add(self._scope(node), node.rest, "opaque")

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
            return _gathered(
                self.elements(e.value, depth + 1) if isinstance(e, ast.Starred) else self.values(e, depth + 1)
                for e in node.elts
            )
        if isinstance(node, ast.Name):
            return self._named(node, self.elements, depth)
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
            return self.values(node.elt, depth + 1)
        if isinstance(node, ast.Call) and self._keeps_elements(node.func):
            return self.elements(node.args[0], depth + 1) if len(node.args) == 1 else None
        return None

    def _keeps_elements(self, func: ast.expr) -> bool:
        """Whether *func* is a built-in that returns its argument's elements, and nothing here rebinds it."""
        if not (isinstance(func, ast.Name) and func.id in _SAME_ELEMENTS):
            return False
        return func.id not in self.bindings.get(self._owner(func), {})

    def _named(self, name: ast.Name, read, depth: int) -> list[str] | None:
        """What *name* holds: *read* reads an assigned value, and a loop target takes its iterable's elements."""
        owner = self._owner(name)
        if isinstance(owner, ast.ClassDef) and not _bound_above(owner, name):
            return None
        bindings = self.bindings.get(owner, {}).get(name.id) or [("opaque", None)]
        return _gathered(
            None if value is None or kind == "opaque" else (self.elements if kind == "each" else read)(value, depth + 1)
            for kind, value in bindings
        )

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
