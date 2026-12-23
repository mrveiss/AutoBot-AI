# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Lexical scope for :mod:`testkit.stub_vacuity` (#23531): which import a name means, which same-file helper a call
reaches, and whether a ``sys.modules`` pop has run by the time an import does."""

from __future__ import annotations

import ast
from typing import Iterable

FuncNode = ast.FunctionDef | ast.AsyncFunctionDef
_FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)
_SELF_NAMES = frozenset({"self", "cls"})
_SETUP_HOOKS = frozenset(
    {"setup_module", "setup_function", "setup_method", "setup_class", "setup", "setUp", "setUpClass"}
    | {"setUpModule", "asyncSetUp"}
)


def _name_of(node: ast.AST) -> str | None:
    return node.id if isinstance(node, ast.Name) else getattr(node, "attr", None)


def _param_names(fn: FuncNode) -> set[str]:
    args = fn.args
    every = [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]
    return {a.arg for a in every if a is not None}


def _encloses(node: ast.AST, line: int) -> bool:
    return node.lineno <= line <= (node.end_lineno or node.lineno)


class Scopes:
    """The functions, classes and calls of one file, indexed for scope questions."""

    def __init__(self, nodes: Iterable[ast.AST]) -> None:
        nodes = tuple(nodes)
        self.funcs = sorted((n for n in nodes if isinstance(n, _FUNCS)), key=lambda n: n.lineno)
        self.classes = sorted((n for n in nodes if isinstance(n, ast.ClassDef)), key=lambda n: n.lineno)
        self.calls: dict[str | None, list[int]] = {}
        for node in nodes:
            if isinstance(node, ast.Call):
                self.calls.setdefault(_name_of(node.func), []).append(node.lineno)
        self.globals = {
            fn: {x for n in ast.walk(fn) if isinstance(n, ast.Global) for x in n.names} for fn in self.funcs
        }
        self.method_of = {s: c for c in self.classes for s in c.body if isinstance(s, _FUNCS)}
        self._chains: dict[int, list[FuncNode]] = {}
        for fn in self.funcs:  # outermost first, since ``funcs`` is in line order
            for line in range(fn.lineno, (fn.end_lineno or fn.lineno) + 1):
                self._chains.setdefault(line, []).append(fn)

    def chain(self, line: int) -> list[FuncNode]:
        """The functions enclosing *line*, outermost first."""
        return self._chains.get(line, [])

    # --- names ----------------------------------------------------------------------------------------

    def bindings(self, name: str, line: int, imports: list[tuple[str, int]]) -> list[tuple[str, int]]:
        """``(dotted path, import line)`` that *name* can mean at *line*, one per path: an import in a function that
        does not enclose the use is invisible, and a parameter shadows every import from outside its function."""
        chain = self.chain(line)
        floor = max((i for i, fn in enumerate(chain) if name in _param_names(fn)), default=-1)
        found: dict[str, list[tuple[int, int]]] = {}
        for full, at in imports:
            owners = self.chain(at)
            owner = owners[-1] if owners and name not in self.globals[owners[-1]] else None
            if owner is not None and owner not in chain:
                continue
            depth = -1 if owner is None else chain.index(owner)
            if depth >= floor:
                found.setdefault(full, []).append((depth, at))
        return [(full, _latest(seen, line)) for full, seen in found.items()]

    # --- helpers --------------------------------------------------------------------------------------

    def helpers_for(self, call: ast.Call) -> list[FuncNode]:
        """The same-file functions *call* can reach, by owner and not by name alone."""
        name = _name_of(call.func)
        named = [fn for fn in self.funcs if fn.name == name]
        if not isinstance(call.func, ast.Attribute):
            return self._plain(named, call.lineno)
        receiver = call.func.value
        receiver = receiver.func if isinstance(receiver, ast.Call) else receiver
        if _name_of(receiver) in _SELF_NAMES:
            own = [c for c in self.classes if _encloses(c, call.lineno)]
        else:
            own = [c for c in self.classes if c.name == _name_of(receiver)]
            if not own:
                return named  # an unknown receiver: any definition may be the one
        return self._method(own[-1], name, set()) if own else named

    def _plain(self, named: list[FuncNode], line: int) -> list[FuncNode]:
        chain = self.chain(line)
        seen = []
        for fn in named:
            parents = [p for p in self.chain(fn.lineno) if p is not fn]
            if fn not in self.method_of and (not parents or parents[-1] in chain):
                seen.append((len(parents), fn))
        deepest = max((depth for depth, _ in seen), default=0)
        return [fn for depth, fn in seen if depth == deepest]

    def _method(self, cls: ast.ClassDef, name: str | None, visited: set[ast.ClassDef]) -> list[FuncNode]:
        """*name* on *cls*, else on its same-file bases."""
        visited.add(cls)
        own = [s for s in cls.body if isinstance(s, _FUNCS) and s.name == name]
        if own:
            return own[-1:]
        bases = {_name_of(b) for b in cls.bases}
        for base in self.classes:
            if base.name in bases and base not in visited:
                found = self._method(base, name, visited)
                if found:
                    return found
        return []

    # --- displacement ---------------------------------------------------------------------------------

    def ran_before(self, site: int, import_line: int, visited: frozenset[FuncNode] = frozenset()) -> bool:
        """Has the statement at line *site* executed by the time the import at *import_line* does?"""
        owners = self.chain(site)
        if not owners or owners[-1] in self.chain(import_line):
            return site < import_line
        fn = owners[-1]
        if self._runs_before_tests(fn, import_line):
            return True
        return fn not in visited and any(
            self.ran_before(at, import_line, visited | {fn}) for at in self.calls.get(fn.name, ())
        )

    def _runs_before_tests(self, fn: FuncNode, import_line: int) -> bool:
        """A setup hook, an autouse fixture or a requested fixture runs before the function that imports."""
        users = self.chain(import_line)
        if not users:
            return False
        if fn.name in _SETUP_HOOKS:
            return True
        for dec in fn.decorator_list:
            call = dec if isinstance(dec, ast.Call) else None
            if _name_of(call.func if call else dec) != "fixture":
                continue
            autouse = any(
                k.arg == "autouse" and getattr(k.value, "value", False) for k in (call.keywords if call else [])
            )
            return autouse or any(fn.name in _param_names(user) for user in users)
        return False


def _latest(seen: list[tuple[int, int]], line: int) -> int:
    """The import line in force at *line*: innermost scope, then the last one above the use."""
    deepest = max(depth for depth, _ in seen)
    lines = [at for depth, at in seen if depth == deepest]
    before = [at for at in lines if at <= line]
    return max(before) if before else min(lines)
