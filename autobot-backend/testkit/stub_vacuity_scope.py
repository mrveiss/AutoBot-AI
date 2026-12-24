# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Lexical scope for :mod:`testkit.stub_vacuity` (#23531): which import a name means, which same-file helper a call
reaches, whether a ``sys.modules`` pop has run by the time an import does, and whether a configuration applies to
the test that asserts."""

from __future__ import annotations

import ast
from typing import Iterable

FuncNode = ast.FunctionDef | ast.AsyncFunctionDef
Host = tuple[ast.ClassDef, ...]
# One way the runner reaches a line: the functions run, the test/hook/fixture it enters by, the classes serving it.
Route = tuple[frozenset[FuncNode], FuncNode | None, Host]
_FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)
_SELF_NAMES = frozenset({"self", "cls"})
_UNITTEST_HOOKS = frozenset({"setUp", "setUpClass", "asyncSetUp"})  # run on a ``TestCase`` only
# Nose's ``setup`` is not here: pytest 8 dropped it.
_SETUP_HOOKS = _UNITTEST_HOOKS | {"setup_module", "setup_function", "setup_method", "setup_class", "setUpModule"}
_MODULE_HOOKS = frozenset({"setup_module", "setUpModule", "setup_function"})  # the rest are class hooks


def _name_of(node: ast.AST) -> str | None:
    return node.id if isinstance(node, ast.Name) else getattr(node, "attr", None)


def _param_names(fn: FuncNode) -> set[str]:
    args = fn.args
    every = [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]
    return {a.arg for a in every if a is not None}


def _encloses(node: ast.AST, line: int) -> bool:
    return node.lineno <= line <= (node.end_lineno or node.lineno)


def _root_name(node: ast.AST) -> str | None:
    while isinstance(node, (ast.Attribute, ast.Subscript, ast.Starred)):
        node = node.value
    return node.id if isinstance(node, ast.Name) else None


def target_names(target: ast.AST | None) -> set[str]:
    """The variables an assignment to *target* writes."""
    if isinstance(target, (ast.Tuple, ast.List)):
        return set().union(*(target_names(e) for e in target.elts)) if target.elts else set()
    name = _root_name(target) if target is not None else None
    return {name} if name else set()


def _inner_names(nodes: Iterable[ast.AST]) -> dict[ast.AST, ast.expr | None]:
    """``{name: iterable}`` for names a comprehension binds, and ``{name: None}`` for a lambda's parameters."""
    found: dict[ast.AST, ast.expr | None] = {}
    for node in nodes:  # breadth-first, so an inner binding overrides an outer one
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            bound = {name: g.iter for g in node.generators for name in target_names(g.target)}
        elif isinstance(node, ast.Lambda):
            bound = dict.fromkeys(_param_names(node))
        else:
            continue
        found.update({n: bound[n.id] for n in ast.walk(node) if isinstance(n, ast.Name) and n.id in bound})
    return found


def _declared_names(node: ast.AST) -> set[str]:
    """The names a ``def``, ``class`` or ``import`` statement binds where it stands."""
    if isinstance(node, (*_FUNCS, ast.ClassDef)):
        return {node.name}
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        return {a.asname or a.name.partition(".")[0] for a in node.names}
    return set()


def _own_scope(fn: FuncNode) -> tuple[set[str], set[str], set[str]]:
    """``(bound, global, nonlocal)`` names of *fn*'s own body: assignment, ``import``, ``def``, ``class`` and the
    declarations made there, not those of nested function, lambda or class scopes or of comprehensions."""
    found: set[str] = set()
    declared_global: set[str] = set()
    declared_nonlocal: set[str] = set()
    pending: list[ast.AST] = list(fn.body)
    while pending:
        node = pending.pop()
        found |= _declared_names(node)
        if isinstance(node, (*_FUNCS, ast.ClassDef, ast.Lambda)):
            continue
        if isinstance(node, ast.Global):
            declared_global.update(node.names)
        elif isinstance(node, ast.Nonlocal):
            declared_nonlocal.update(node.names)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            found.add(node.id)
        is_loop = isinstance(node, ast.comprehension)
        pending += [node.iter, *node.ifs] if is_loop else ast.iter_child_nodes(node)
    return found, declared_global, declared_nonlocal


def _autouse(fn: FuncNode) -> bool | None:
    """The ``autouse`` flag of a fixture, or None when *fn* is not one."""
    for dec in fn.decorator_list:
        call = dec if isinstance(dec, ast.Call) else None
        if _name_of(call.func if call else dec) == "fixture":
            keywords = call.keywords if call else []
            return any(k.arg == "autouse" and getattr(k.value, "value", False) for k in keywords)
    return None


def _is_entry(fn: FuncNode) -> bool:
    """Does the runner call *fn* itself: a test, a setup hook or a fixture?"""
    return fn.name.startswith("test") or fn.name in _SETUP_HOOKS or _autouse(fn) is not None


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
        own = {fn: _own_scope(fn) for fn in self.funcs}
        self.locals = {fn: bound - outer - enclosing for fn, (bound, outer, enclosing) in own.items()}
        self.globals = {fn: names for fn, (_, names, _) in own.items()}
        self.nonlocals = {fn: names for fn, (_, _, names) in own.items()}
        self.inner = _inner_names(nodes)
        self._index_assignments(nodes)
        self.method_of = {s: c for c in self.classes for s in c.body if isinstance(s, _FUNCS)}
        self.decorated = {
            line: node
            for node in (*self.funcs, *self.classes)
            for dec in node.decorator_list
            for line in range(dec.lineno, (dec.end_lineno or dec.lineno) + 1)
        }
        self._chains: dict[int, list[FuncNode]] = {}
        self._lineages: dict[ast.ClassDef, set[ast.ClassDef]] = {}
        for fn in self.funcs:  # outermost first, since ``funcs`` is in line order
            for line in range(fn.lineno, (fn.end_lineno or fn.lineno) + 1):
                self._chains.setdefault(line, []).append(fn)

    def _index_assignments(self, nodes: Iterable[ast.AST]) -> None:
        """``(line, value)`` of each assignment, by variable name and by ``self.<attr>``."""
        self.assigned: dict[str, list[tuple[int, ast.expr | None]]] = {}
        self.attributes: dict[str, list[tuple[int, ast.expr | None]]] = {}
        for node in nodes:
            if not isinstance(node, (ast.Assign, ast.AnnAssign)):
                continue
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                if isinstance(target, ast.Name):
                    self.assigned.setdefault(target.id, []).append((node.lineno, node.value))
                elif isinstance(target, ast.Attribute) and _name_of(target.value) in _SELF_NAMES:
                    self.attributes.setdefault(target.attr, []).append((node.lineno, node.value))

    def chain(self, line: int) -> list[FuncNode]:
        """The functions enclosing *line*, outermost first."""
        return self._chains.get(line, [])

    # --- names ----------------------------------------------------------------------------------------

    def visible(self, name: str, line: int, ats: Iterable[int]) -> list[tuple[int, int]]:
        """``(depth, line)`` of the bindings of *name*, made at lines *ats*, that a use at *line* can see. A binding in
        a function or class body that does not enclose the use is invisible, a parameter or a local assignment
        shadows every binding from outside its function, and a ``global`` leaves only the module's."""
        chain = self.chain(line)
        floor, ceiling = self._depth_range(name, chain)
        here = self._class_body(line)
        seen, in_class = [], []
        for at in ats:
            body = self._class_body(at)
            if body is not None:
                if body is here:
                    in_class.append((len(chain), at))
                continue
            owner = self._owner(name, at)
            if owner is not None and owner not in chain:
                continue
            depth = -1 if owner is None else chain.index(owner)
            if floor <= depth <= ceiling:
                seen.append((depth, at))
        return in_class or seen

    def _binds(self, fn: FuncNode, name: str) -> bool:
        return name in _param_names(fn) or name in self.locals[fn]

    def _depth_range(self, name: str, chain: list[FuncNode]) -> tuple[int, int]:
        """The lowest and highest depth of *chain* whose binding of *name* a use inside it reads: decided by the
        innermost function that declares it ``global`` (module only) or binds it."""
        for depth in reversed(range(len(chain))):
            if name in self.globals[chain[depth]]:
                return -1, -1
            if self._binds(chain[depth], name):
                return depth, len(chain)
        return -1, len(chain)

    def _owner(self, name: str, at: int) -> FuncNode | None:
        """The function in whose scope the binding of *name* at line *at* lands, None for the module's."""
        owners = [fn for fn in self.chain(at) if not (fn.name == name and fn.lineno == at)]
        if owners and name in self.nonlocals[owners[-1]]:  # the nearest enclosing function that binds it
            owners.pop()
            while owners and not self._binds(owners[-1], name):
                owners.pop()
        return owners[-1] if owners and name not in self.globals[owners[-1]] else None

    def _class_body(self, line: int) -> ast.ClassDef | None:
        """The class whose body, not one of its methods, holds *line*."""
        own = [c for c in self.classes if c.lineno < line <= (c.end_lineno or c.lineno)]
        chain = self.chain(line)
        return own[-1] if own and not (chain and chain[-1].lineno > own[-1].lineno) else None

    def bindings(self, name: str, line: int, imports: list[tuple[str, int]]) -> list[tuple[str, int]]:
        """``(dotted path, import line)`` that *name* can mean at *line*, one per path (:meth:`visible`)."""
        depths = {at: depth for depth, at in self.visible(name, line, [at for _, at in imports])}
        found: dict[str, list[tuple[int, int]]] = {}
        for full, at in imports:
            if at in depths:
                found.setdefault(full, []).append((depths[at], at))
        return [(full, _latest(seen, line)) for full, seen in found.items()]

    # --- helpers --------------------------------------------------------------------------------------

    def helpers_for(self, call: ast.Call) -> list[FuncNode]:
        """The same-file functions *call* can reach, by scope and owner and not by name alone. A method is reached
        through ``self``/``cls``/``super()`` or a receiver known to be its class, never through an unknown one. A name
        a comprehension or lambda binds is such an unknown."""
        name = _name_of(call.func)
        named = [fn for fn in self.funcs if fn.name == name]
        if not named:  # most calls: nothing in this file to reach, so no class walk
            return []
        if not isinstance(call.func, ast.Attribute):
            return [] if call.func in self.inner else self._plain(name, named, call.lineno)
        receiver = call.func.value
        constructed = isinstance(receiver, ast.Call)
        receiver = receiver.func if constructed else receiver
        own = [c for c in self.classes if _encloses(c, call.lineno)]
        if isinstance(receiver, ast.Attribute) and not constructed and _name_of(receiver.value) in _SELF_NAMES:
            cls = self._instance_attr(own[-1], receiver.attr) if own else None
            return self._method(cls, name, set()) if cls else []
        if not isinstance(receiver, ast.Name) or receiver in self.inner:
            return []
        if constructed and receiver.id == "super":
            return self._inherited(own[-1], name) if own else []
        if receiver.id in _SELF_NAMES:
            return self._on_self(own[-1], name) if own else []
        cls = self._class_named(receiver.id, call.lineno)
        if cls is None and not constructed:
            cls = self._instance_of(receiver.id, call.lineno)
        return self._method(cls, name, set()) if cls else []

    def _class_named(self, name: str, line: int, but: ast.ClassDef | None = None) -> ast.ClassDef | None:
        """The same-file class that *name* means at *line*, never *but* itself: the innermost, then latest, definition.
        In the reference's own scope only one at or above *line* counts; a function body reaches any definition from
        outside it, the last of which is in force by the time it runs.
        """
        classes = {c.lineno: c for c in self.classes if c.name == name and c is not but}
        innermost = len(self.chain(line)) - 1
        seen = [(d, at) for d, at in self.visible(name, line, classes) if at <= line or d < innermost]
        return classes[max(seen)[1]] if seen else None

    def _bases(self, cls: ast.ClassDef) -> list[ast.ClassDef]:
        """The same-file classes the base names of *cls* mean where it is defined."""
        found = [self._class_named(b.id, cls.lineno, cls) for b in cls.bases if isinstance(b, ast.Name)]
        return [base for base in found if base is not None]

    def _instance_of(self, name: str, line: int) -> ast.ClassDef | None:
        """The class of variable *name* at *line*, when every visible assignment constructs that one class."""
        values = dict(self.assigned.get(name, ()))
        return self._one_class((at, values[at]) for _, at in self.visible(name, line, values))

    def _instance_attr(self, cls: ast.ClassDef, attr: str) -> ast.ClassDef | None:
        """The class of ``self.<attr>`` in *cls*, when every assignment in it and its bases constructs that one."""
        family = self._lineage(cls)
        values = self.attributes.get(attr, ())
        return self._one_class((at, v) for at, v in values if any(_encloses(c, at) for c in family))

    def _one_class(self, values: Iterable[tuple[int, ast.expr | None]]) -> ast.ClassDef | None:
        """The one same-file class every ``(line, value)`` constructs, else None."""
        found = set()
        for at, value in values:
            func = value.func if isinstance(value, ast.Call) else None
            found.add(self._class_named(func.id, at) if isinstance(func, ast.Name) else None)
        return found.pop() if len(found) == 1 else None

    def _inherited(self, cls: ast.ClassDef, name: str | None) -> list[FuncNode]:
        """``super().name`` in *cls*: the method on its same-file bases."""
        for base in self._bases(cls):
            found = self._method(base, name, {cls})
            if found:
                return found
        return []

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
                pending += self._bases(node)
        self._lineages[cls] = seen
        return seen

    def _plain(self, name: str, named: list[FuncNode], line: int) -> list[FuncNode]:
        functions = {fn.lineno: fn for fn in named if fn not in self.method_of}
        seen = self.visible(name, line, functions)
        deepest = max((depth for depth, _ in seen), default=0)
        return [functions[at] for depth, at in seen if depth == deepest]

    def _method(self, cls: ast.ClassDef, name: str | None, visited: set[ast.ClassDef]) -> list[FuncNode]:
        """*name* on *cls*, else on its same-file bases."""
        visited.add(cls)
        own = [s for s in cls.body if isinstance(s, _FUNCS) and s.name == name]
        if own:
            return own[-1:]
        for base in self._bases(cls):
            if base not in visited:
                found = self._method(base, name, visited)
                if found:
                    return found
        return []

    # --- displacement ---------------------------------------------------------------------------------

    def displaced(self, sites: list[int], import_line: int) -> bool:
        """Under every host `_hosts` finds for the import, has a pop at one of *sites* run before it? Inside a class
        the hosts are classes only, so a caller from outside the class is not consulted (#23683)."""
        hosts = self._hosts(import_line, frozenset()) or [()]
        return all(any(self._ran_before(site, import_line, host) for site in sites) for host in hosts)

    def _ran_before(self, site: int, import_line: int, host: Host, visited: frozenset[FuncNode] = frozenset()) -> bool:
        """Has the statement at line *site* executed by the time *host* runs the import at *import_line*?"""
        owners = self.chain(site)
        if not owners or owners[-1] in self.chain(import_line):
            return site < import_line
        fn = owners[-1]
        if not self._seen_by(fn, host):
            return False
        if self._runs_before_tests(fn, import_line, host):
            return True
        return fn not in visited and any(
            self._ran_before(call.lineno, import_line, host, visited | {fn}) for call in self._callers(fn)
        )

    def _callers(self, fn: FuncNode) -> list[ast.Call]:
        """The same-file calls that reach *fn*."""
        return [call for call in self.calls.get(fn.name, ()) if fn in self.helpers_for(call)]

    def _runs_before_tests(self, fn: FuncNode, import_line: int, host: Host) -> bool:
        """A setup hook, an autouse fixture or a requested fixture runs before the function that imports."""
        nested = len(self.chain(fn.lineno)) > 1  # the runner never sees a function inside a function
        if nested or not self.chain(import_line) or not self._applies(fn, host):
            return False
        autouse = _autouse(fn)
        if autouse is None:
            return fn.name in _SETUP_HOOKS
        return autouse or fn.name in self._requested(import_line, host)

    def _applies(self, fn: FuncNode, host: Host) -> bool:
        """Inside a class, a hook or fixture serves only the classes that run that definition (not one that overrides it
        without ``super()``). At module level, the only hooks pytest runs are module setup, for every test, and
        ``setup_function``, for module-level test functions; a fixture is shadowed by a class's fixture of its name."""
        owner = self.method_of.get(fn)
        hook = fn.name in _SETUP_HOOKS and _autouse(fn) is None
        if owner is None:
            if hook and fn.name == "setup_function":
                return not host
            if hook:
                return fn.name in _MODULE_HOOKS
            return _autouse(fn) is None or all(self._unshadowed(c, fn) for c in host)
        if hook and fn.name in _MODULE_HOOKS:
            return False
        serves = [c for c in host if owner in self._lineage(c) and self._runs_method(c, fn)]
        if hook and fn.name in _UNITTEST_HOOKS:
            return any(self._is_testcase(c) for c in serves)
        return bool(serves)

    def _unshadowed(self, cls: ast.ClassDef, fixture: FuncNode) -> bool:
        """Does module-level *fixture* still run for *cls*: no fixture of its name there, or one that requests it?"""
        own = self._method(cls, fixture.name, set())
        return not own or _autouse(own[0]) is None or fixture.name in _param_names(own[0])

    def _seen_by(self, fn: FuncNode, host: Host) -> bool:
        """False when *fn* is a method of the classes in *host* that each of them overrides without reaching it."""
        owner = self.method_of.get(fn)
        related = [c for c in host if owner in self._lineage(c)]
        return not related or any(self._runs_method(c, fn) for c in related)

    def _hosts(self, line: int, visited: frozenset[FuncNode]) -> list[Host]:
        """Each way the runner reaches *line*, as the classes serving it: one per collected class that runs the
        innermost enclosing one's code, or that class itself when none does; outside any class, those of the
        enclosing function's call sites, plus a class-less one for a test, fixture, setup hook or module-level call."""
        own = tuple(c for c in self.classes if _encloses(c, line))
        if own:
            method = next((f for f in self.chain(line) if self.method_of.get(f) is own[-1]), None)
            heirs = [c for c in self.classes if own[-1] in self._lineage(c) and self._collected(c)]
            runs = [c for c in heirs if method is None or self._runs_method(c, method)]
            return [(*own[:-1], c) for c in runs or own[-1:]]
        chain = self.chain(line)
        if not chain:
            return [()]
        fn = chain[-1]
        if fn in visited:
            return []
        found = [host for call in self._callers(fn) for host in self._hosts(call.lineno, visited | {fn})]
        if _is_entry(fn):
            found.append(())
        return list(dict.fromkeys(found))

    def _runs_method(self, cls: ast.ClassDef, method: FuncNode, visited: frozenset[FuncNode] = frozenset()) -> bool:
        """Does *cls* run *method*: inherited, or reached by ``super()`` or a base's name from a method it runs?"""
        if method in self._method(cls, method.name, set()):
            return True
        family = self._lineage(cls)
        seen = visited | {method}
        for call in self._callers_by_name(method, family):
            caller = next((f for f in reversed(self.chain(call.lineno)) if f in self.method_of), None)
            if caller is None or (caller not in seen and self._runs_method(cls, caller, seen)):
                return True
        return False

    def _callers_by_name(self, method: FuncNode, family: set[ast.ClassDef]) -> list[ast.Call]:
        """The calls inside *family* that reach *method* other than through ``self``/``cls``."""
        return [
            call
            for call in self.calls.get(method.name, ())
            if any(_encloses(c, call.lineno) for c in family)
            and not (isinstance(call.func, ast.Attribute) and _name_of(call.func.value) in _SELF_NAMES)
            and method in self.helpers_for(call)
        ]

    def _collected(self, cls: ast.ClassDef) -> bool:
        """Does the runner collect *cls*: a ``Test`` prefix, or a ``TestCase`` base?"""
        return cls.name.startswith("Test") or self._is_testcase(cls)

    def _is_testcase(self, cls: ast.ClassDef) -> bool:
        bases = (_name_of(b) or "" for c in self._lineage(cls) for b in c.bases)
        return any(b.endswith("TestCase") for b in bases)

    def _requested(self, import_line: int, host: Host) -> set[str]:
        """Fixture names requested for the import: by parameter, ``usefixtures``, ``pytestmark`` or a fixture."""
        users = self.chain(import_line)
        lexical = [c for c in self.classes if _encloses(c, import_line)]
        classes = list(dict.fromkeys([*lexical, *(k for c in host for k in self._lineage(c))]))
        marks = [d for node in [*users, *classes] for d in node.decorator_list]
        for body in [self.module_body, *(c.body for c in classes)]:
            marks += _pytestmarks(body)
        names = _usefixtures(marks).union(*(_param_names(user) for user in users))
        # A module autouse name stays requested when a class overrides it, so the override runs.
        names |= {f.name for f in self.funcs if _autouse(f) and f not in self.method_of}
        fixtures = [f for f in self.funcs if _autouse(f) is not None and self._applies(f, host)]
        names = names.union(*(_param_names(f) for f in fixtures if _autouse(f)))
        while True:  # to a fixed point: a fixture's parameters are requests too
            more = names.union(*(_param_names(f) for f in fixtures if f.name in names))
            if more == names:
                return names
            names = more

    # --- configuration --------------------------------------------------------------------------------

    def configured(self, sites: set[int], use: int) -> bool:
        """On every way the runner reaches line *use*, does a configuration at one of *sites* apply?"""
        if not sites:
            return False
        own = tuple(c for c in self.classes if _encloses(c, use))
        alone: Route = (frozenset(self.chain(use)), next(iter(self.chain(use)), None), own)
        routes = self._routes(use, frozenset()) or [alone]  # nothing in the file calls it
        return all(any(self._applies_on(site, route) for site in sites) for route in routes)

    def _routes(self, line: int, visited: frozenset[FuncNode]) -> list[Route]:
        """A test, hook or fixture is entered by the runner; any other function through its same-file callers."""
        chain = self.chain(line)
        if not chain:
            return [(frozenset(), None, ())]
        outer = chain[0]
        if _is_entry(outer):
            return [(frozenset(chain), outer, host) for host in self._hosts(line, frozenset()) or [()]]
        if outer in visited:
            return []
        return [
            (funcs.union(chain), entry, host)
            for call in self._callers(outer)
            for funcs, entry, host in self._routes(call.lineno, visited | {outer})
        ]

    def _applies_on(self, site: int, route: Route, visited: frozenset[FuncNode] = frozenset()) -> bool:
        """Does the statement at line *site* run for *route*: at module or class level, under a decorator of what runs,
        in a function on the route, in a hook or fixture pytest runs for it, or in a helper one of those calls?"""
        funcs, entry, host = route
        decorated = self.decorated.get(site)
        if isinstance(decorated, ast.ClassDef):
            return any(decorated in self._lineage(c) for c in host)
        owners = self.chain(site)
        owner = decorated or (owners[-1] if owners else None)
        if owner is None or owner in funcs:
            return True
        if not self._seen_by(owner, host):
            return False
        if entry is not None and self._runs_before_tests(owner, entry.lineno, host):
            return True
        return owner not in visited and any(
            self._applies_on(call.lineno, route, visited | {owner}) for call in self._callers(owner)
        )


def _latest(seen: list[tuple[int, int]], line: int) -> int:
    """The import line in force at *line*: innermost scope, then the last one above the use."""
    deepest = max(depth for depth, _ in seen)
    lines = [at for depth, at in seen if depth == deepest]
    before = [at for at in lines if at <= line]
    return max(before) if before else min(lines)
