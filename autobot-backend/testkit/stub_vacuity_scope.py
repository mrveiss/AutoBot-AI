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
Host = tuple[ast.ClassDef, ...]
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


def _local_stores(fn: FuncNode) -> set[str]:
    """Names *fn* itself assigns, so local to it: not those of nested scopes, comprehensions or ``global``."""
    found: set[str] = set()
    outer: set[str] = set()
    pending: list[ast.AST] = list(fn.body)
    while pending:
        node = pending.pop()
        if isinstance(node, (*_FUNCS, ast.ClassDef, ast.Lambda)):
            continue
        if isinstance(node, (ast.Global, ast.Nonlocal)):
            outer.update(node.names)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            found.add(node.id)
        is_loop = isinstance(node, ast.comprehension)
        pending += [node.iter, *node.ifs] if is_loop else ast.iter_child_nodes(node)
    return found - outer


def _autouse(fn: FuncNode) -> bool | None:
    """The ``autouse`` flag of a fixture, or None when *fn* is not one."""
    for dec in fn.decorator_list:
        call = dec if isinstance(dec, ast.Call) else None
        if _name_of(call.func if call else dec) == "fixture":
            keywords = call.keywords if call else []
            return any(k.arg == "autouse" and getattr(k.value, "value", False) for k in keywords)
    return None


def _usefixtures(marks: Iterable[ast.expr]) -> set[str]:
    """The fixture names in every ``usefixtures(...)`` call among *marks*."""
    return {
        arg.value
        for mark in marks
        for node in ast.walk(mark)
        if isinstance(node, ast.Call) and _name_of(node.func) == "usefixtures"
        for arg in node.args
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str)
    }


def _pytestmarks(body: list[ast.stmt]) -> list[ast.expr]:
    return [s.value for s in body if isinstance(s, ast.Assign) and any(_name_of(t) == "pytestmark" for t in s.targets)]


class Scopes:
    """The functions, classes and calls of one file, indexed for scope questions."""

    def __init__(self, nodes: Iterable[ast.AST]) -> None:
        nodes = tuple(nodes)
        self.funcs = sorted((n for n in nodes if isinstance(n, _FUNCS)), key=lambda n: n.lineno)
        self.classes = sorted((n for n in nodes if isinstance(n, ast.ClassDef)), key=lambda n: n.lineno)
        self.module_body = next((n.body for n in nodes if isinstance(n, ast.Module)), [])
        self.calls: dict[str | None, list[ast.Call]] = {}
        for node in nodes:
            if isinstance(node, ast.Call):
                self.calls.setdefault(_name_of(node.func), []).append(node)
        self.globals = {
            fn: {x for n in ast.walk(fn) if isinstance(n, ast.Global) for x in n.names} for fn in self.funcs
        }
        self.locals = {fn: _local_stores(fn) for fn in self.funcs}
        self.method_of = {s: c for c in self.classes for s in c.body if isinstance(s, _FUNCS)}
        self._chains: dict[int, list[FuncNode]] = {}
        self._lineages: dict[ast.ClassDef, set[ast.ClassDef]] = {}
        for fn in self.funcs:  # outermost first, since ``funcs`` is in line order
            for line in range(fn.lineno, (fn.end_lineno or fn.lineno) + 1):
                self._chains.setdefault(line, []).append(fn)

    def chain(self, line: int) -> list[FuncNode]:
        """The functions enclosing *line*, outermost first."""
        return self._chains.get(line, [])

    # --- names ----------------------------------------------------------------------------------------

    def bindings(self, name: str, line: int, imports: list[tuple[str, int]]) -> list[tuple[str, int]]:
        """``(dotted path, import line)`` that *name* can mean at *line*, one per path: an import in a function that
        does not enclose the use is invisible, and a parameter or a local assignment shadows every import from
        outside its function."""
        chain = self.chain(line)
        shadows = (i for i, fn in enumerate(chain) if name in _param_names(fn) or name in self.locals[fn])
        floor = max(shadows, default=-1)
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
        if not named:  # most calls: nothing in this file to reach, so no class walk
            return []
        if not isinstance(call.func, ast.Attribute):
            return self._plain(named, call.lineno)
        methods = [fn for fn in named if fn in self.method_of]  # an attribute call never reaches a plain function
        receiver = call.func.value
        receiver = receiver.func if isinstance(receiver, ast.Call) else receiver
        if _name_of(receiver) in _SELF_NAMES:
            own = [c for c in self.classes if _encloses(c, call.lineno)]
            return self._on_self(own[-1], name) if own else methods
        own = [c for c in self.classes if c.name == _name_of(receiver)]
        # an unknown receiver: any method of that name may be the one
        return self._method(own[-1], name, set()) if own else methods

    def _on_self(self, cls: ast.ClassDef, name: str | None) -> list[FuncNode]:
        """``self.name`` in *cls*: its own or inherited method, else what its same-file subclasses supply."""
        found = self._method(cls, name, set())
        if found:
            return found
        subclasses = [c for c in self.classes if cls in self._lineage(c)]
        return list(dict.fromkeys(fn for c in subclasses for fn in self._method(c, name, set())))

    def _lineage(self, cls: ast.ClassDef) -> set[ast.ClassDef]:
        """*cls* and all its same-file bases, walked once per class."""
        if cls in self._lineages:
            return self._lineages[cls]
        seen: set[ast.ClassDef] = set()
        pending = [cls]
        while pending:
            node = pending.pop()
            if node not in seen:
                seen.add(node)
                bases = {_name_of(b) for b in node.bases}
                pending += [c for c in self.classes if c.name in bases]
        self._lineages[cls] = seen
        return seen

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

    def displaced(self, sites: list[int], import_line: int) -> bool:
        """Under every class or caller that reaches the import, has a pop at one of *sites* run before it?"""
        hosts = self._hosts(import_line, frozenset()) or [()]
        return all(any(self._ran_before(site, import_line, host) for site in sites) for host in hosts)

    def _ran_before(self, site: int, import_line: int, host: Host, visited: frozenset[FuncNode] = frozenset()) -> bool:
        """Has the statement at line *site* executed by the time *host* runs the import at *import_line*?"""
        owners = self.chain(site)
        if not owners or owners[-1] in self.chain(import_line):
            return site < import_line
        fn = owners[-1]
        if self._runs_before_tests(fn, import_line, host):
            return True
        return fn not in visited and any(
            self._ran_before(call.lineno, import_line, host, visited | {fn})
            for call in self.calls.get(fn.name, ())
            if fn in self.helpers_for(call)
        )

    def _runs_before_tests(self, fn: FuncNode, import_line: int, host: Host) -> bool:
        """A setup hook, an autouse fixture or a requested fixture runs before the function that imports."""
        if not self.chain(import_line) or not self._applies(fn, host):
            return False
        if fn.name in _SETUP_HOOKS:
            return True
        autouse = _autouse(fn)
        if autouse is None:
            return False
        return autouse or fn.name in self._requested(import_line, host)

    def _applies(self, fn: FuncNode, host: Host) -> bool:
        """A hook or fixture inside a class serves only that class and its subclasses."""
        owner = self.method_of.get(fn)
        return owner is None or any(owner in self._lineage(c) for c in host)

    def _hosts(self, line: int, visited: frozenset[FuncNode]) -> list[Host]:
        """Each way the runner reaches *line*, as the classes serving it: one per collected class that is or inherits
        the innermost enclosing one; outside any class, those of the enclosing function's call sites, plus a
        class-less one for a test, an uncalled function or a module-level call."""
        own = tuple(c for c in self.classes if _encloses(c, line))
        if own:
            runs = [c for c in self.classes if own[-1] in self._lineage(c) and self._collected(c)]
            return [(*own[:-1], c) for c in runs or own[-1:]]
        chain = self.chain(line)
        if not chain:
            return [()]
        fn = chain[-1]
        if fn in visited:
            return []
        calls = [call for call in self.calls.get(fn.name, ()) if fn in self.helpers_for(call)]
        found = [host for call in calls for host in self._hosts(call.lineno, visited | {fn})]
        if not calls or fn.name.startswith("test"):
            found.append(())
        return list(dict.fromkeys(found))

    def _collected(self, cls: ast.ClassDef) -> bool:
        """Does the runner collect *cls*: a ``Test`` prefix, or a ``TestCase`` base?"""
        bases = (_name_of(b) or "" for c in self._lineage(cls) for b in c.bases)
        return cls.name.startswith("Test") or any(b.endswith("TestCase") for b in bases)

    def _requested(self, import_line: int, host: Host) -> set[str]:
        """Fixture names requested for the import: by parameter, ``usefixtures``, ``pytestmark`` or a fixture."""
        users = self.chain(import_line)
        classes = [c for c in self.classes if _encloses(c, import_line)]
        marks = [d for node in [*users, *classes] for d in node.decorator_list]
        for body in [self.module_body, *(c.body for c in classes)]:
            marks += _pytestmarks(body)
        names = _usefixtures(marks).union(*(_param_names(user) for user in users))
        fixtures = [f for f in self.funcs if _autouse(f) is not None and self._applies(f, host)]
        names = names.union(*(_param_names(f) for f in fixtures if _autouse(f)))
        while True:  # to a fixed point: a fixture's parameters are requests too
            more = names.union(*(_param_names(f) for f in fixtures if f.name in names))
            if more == names:
                return names
            names = more


def _latest(seen: list[tuple[int, int]], line: int) -> int:
    """The import line in force at *line*: innermost scope, then the last one above the use."""
    deepest = max(depth for depth, _ in seen)
    lines = [at for depth, at in seen if depth == deepest]
    before = [at for at in lines if at <= line]
    return max(before) if before else min(lines)
