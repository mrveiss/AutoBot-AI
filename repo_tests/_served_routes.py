# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every route of the main backend at the full path it is served, with the names its dependencies mention (#17812).

A router is followed from where the application takes it: a router registry entry, or an ``include_router`` with a
written prefix in the app factory. From there every ``include_router`` is followed, and a path is composed as FastAPI
composes it: mount + the router's own ``APIRouter(prefix=)`` + the include's ``prefix=`` + the route's path. A
dependency of an outer router or of an include applies to every route below it, so it is carried down.

The registry grammar and the literal-prefix reader are the ones in ``autobot_shared.api_routing.router_prefixes``.
That resolver answers per file and follows ``import router as`` only, so it cannot say which router of a file a route
is on, nor follow ``module.router``; both are needed to know a route's dependencies. The walk here is keyed by
``(file, router variable)``, and ``platform_surface_in_user_app_17812_test`` holds it to every mount the shared
resolver finds.

Two other readers cannot give a route's dependencies today either. ``autobot_shared.api_routing.mount_graph`` has
routers and include edges, but no router's own prefix, no registry prefix, no route decorators or ``Depends``, and it
reads a ``dependencies=`` list only where it is written out, not as a named constant.
``repo_tests._route_order`` composes served paths, following ``module.router`` and mount helpers, but carries no
dependencies. Folding the readers into one is its own piece of work.

WHAT THIS CANNOT SEE: routes added by a call (``add_api_route``), a mount or prefix computed at run time, and a check
made inside a handler's body or inside a dependency of another name. A router it cannot place is in ``unplaced``.
"""

from __future__ import annotations

import ast
import posixpath
from collections import defaultdict
from typing import NamedTuple

from repo_tests._unconnected_common import Tree

from autobot_shared.api_routing import router_prefixes
from tools.lint._comment_syntax import code_text
from tools.lint._parse_cache import parse

BACKEND = "autobot-backend"
REGISTRY = f"{BACKEND}/initialization/router_registry"
APP_FACTORY = f"{BACKEND}/app_factory.py"
VERBS = frozenset({"get", "post", "put", "patch", "delete", "head", "options"})
#: Functions that build a gate from their arguments: the whole call is its name, as the arguments say whom it admits.
_GATE_FACTORIES = frozenset({"require_permission", "require_role"})

#: A router: the file that builds it and the variable it is bound to.
Router = tuple[str, str]


class Handler(NamedTuple):
    """One route at one served path, and every name its dependencies mention, those of outer routers included."""

    verb: str
    path: str
    gates: frozenset[str]


class _Include(NamedTuple):
    parent: str  # the expression ``include_router`` is called on
    child: str
    prefix: str | None  # None: written as something other than a literal
    gates: frozenset[str]


class _File(NamedTuple):
    routers: dict[str, tuple[str | None, frozenset[str]]]  # variable -> (own prefix, constructor dependencies)
    routes: list[tuple[str, str, str, frozenset[str]]]  # variable, verb, path, dependencies
    includes: list[_Include]
    imports: dict[str, tuple[str, str]]  # bound name -> (path of the module imported from, name taken)
    constants: dict[str, set[str]]  # module-level name -> the names its value mentions
    lists: set[str]  # the module-level names bound to a list or tuple: expanded, never a gate of their own


def _names(node: ast.AST) -> set[str]:
    """Every name *node* mentions; a gate factory call counts as the call as written, not as its parts."""
    if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) in _GATE_FACTORIES:
        return {ast.unparse(node)}
    found = {getattr(node, "id", getattr(node, "attr", ""))} if isinstance(node, (ast.Name, ast.Attribute)) else set()
    return found.union(*(_names(child) for child in ast.iter_child_nodes(node)))


def _expanded(names: set[str], constants: dict[str, set[str]], lists: set[str]) -> frozenset[str]:
    """*names* with each module-level constant followed; a list gives way to what it holds."""
    return frozenset((names - lists).union(*(constants.get(name, set()) for name in names)))


def _assignments(module: ast.Module) -> dict[str, ast.expr]:
    """``{name: value}`` of every plain module-level assignment, annotated or not."""
    found = {}
    for node in module.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                if isinstance(target, ast.Name):
                    found[target.id] = node.value
    return found


def _keyword(call: ast.Call, name: str) -> ast.expr | None:
    return next((kw.value for kw in call.keywords if kw.arg == name), None)


def _literal(node: ast.expr | None, missing: str | None = "") -> str | None:
    """The string *node* writes out; *missing* when there is no node, None when it is anything else."""
    if node is None:
        return missing
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _declared(call: ast.Call, constants: dict[str, set[str]], lists: set[str]) -> frozenset[str]:
    """Names in ``dependencies=`` of *call*, a module-level list of them followed."""
    value = _keyword(call, "dependencies")
    return _expanded(_names(value) if value is not None else set(), constants, lists)


def _injected(function: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """Names inside ``Depends(...)`` and ``Security(...)`` of the signature, as a default or in an annotation."""
    spec = function.args
    places = [*spec.defaults, *(d for d in spec.kw_defaults if d)]
    places += [a.annotation for a in [*spec.args, *spec.kwonlyargs] if a.annotation is not None]
    calls = [n for place in places for n in ast.walk(place) if isinstance(n, ast.Call)]
    return set().union(*(_names(c) for c in calls if _names(c.func) & {"Depends", "Security"}))  # the whole call


def _route_verbs(call: ast.expr) -> list[str]:
    """The HTTP verbs a decorator registers; empty for a decorator that registers no route."""
    method = getattr(call.func, "attr", "") if isinstance(call, ast.Call) else ""
    if method == "api_route":
        listed = (n for kw in call.keywords if kw.arg == "methods" for n in ast.walk(kw.value))
        return [n.value for n in listed if isinstance(n, ast.Constant)]
    return [method.upper()] if method in VERBS else []


def _routes_of(function: ast.FunctionDef | ast.AsyncFunctionDef, constants: dict, lists: set[str]) -> list:
    found = []
    for call in function.decorator_list:
        verbs = _route_verbs(call)
        if not verbs or not isinstance(call.func.value, ast.Name):
            continue
        path = _literal(call.args[0] if call.args else _keyword(call, "path"))
        gates = _expanded(_injected(function), constants, lists) | _declared(call, constants, lists)
        found += [(call.func.value.id, verb, path, gates) for verb in verbs if path is not None]
    return found


def _include_of(call: ast.Call, constants: dict[str, set[str]], lists: set[str]) -> _Include | None:
    if getattr(call.func, "attr", "") != "include_router":
        return None
    child = call.args[0] if call.args else _keyword(call, "router")
    if child is None:
        return None
    prefix = _literal(_keyword(call, "prefix"))
    return _Include(ast.unparse(call.func.value), ast.unparse(child), prefix, _declared(call, constants, lists))


def _imports_of(node: ast.ImportFrom, rel: str) -> dict[str, tuple[str, str]]:
    """``{bound name: (module path without suffix, name taken)}``; a relative import is read from *rel*."""
    base = posixpath.dirname(rel) if node.level else BACKEND
    base = posixpath.normpath(posixpath.join(base, *[".."] * max(node.level - 1, 0)))
    module = posixpath.join(base, *node.module.split(".")) if node.module else base
    return {alias.asname or alias.name: (module, alias.name) for alias in node.names}


def _read(source: str, rel: str) -> _File:
    module = parse(source)
    assigned = _assignments(module)
    constants = {name: _names(value) for name, value in assigned.items()}
    lists = {name for name, value in assigned.items() if isinstance(value, (ast.List, ast.Tuple))}
    routers = {
        name: (_literal(_keyword(value, "prefix")), _declared(value, constants, lists))
        for name, value in assigned.items()
        if isinstance(value, ast.Call) and "APIRouter" in _names(value.func)
    }
    found = _File(routers, [], [], {}, constants, lists)
    for node in ast.walk(module):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            found.routes.extend(_routes_of(node, constants, lists))
        elif isinstance(node, ast.ImportFrom):
            found.imports.update(_imports_of(node, rel))
        elif isinstance(node, ast.Call):
            include = _include_of(node, constants, lists)
            if include:
                found.includes.append(include)
    return found


class ServedRoutes:
    """``handlers``: every route at every path it is served. ``unplaced``: what could not be followed."""

    def __init__(self, tree: Tree) -> None:
        self._tree = tree
        self._known = frozenset(tree.select(".py", under=(BACKEND,)))
        self._files: dict[str, _File] = {}
        self.unplaced: set[str] = set()
        self.handlers: list[Handler] = []
        self.mounts: dict[Router, set[str]] = defaultdict(set)
        children = self._children()
        for router, prefix in self._roots():
            self._walk(router, prefix, frozenset(), children, frozenset())
        self._handed_application()

    def _file(self, rel: str) -> _File:
        if rel not in self._files:
            self._files[rel] = _read(self._tree.text(rel), rel)
        return self._files[rel]

    def _module_file(self, module: str) -> str | None:
        return next((f for f in (f"{module}.py", f"{module}/__init__.py") if f in self._known), None)

    def _router(self, rel: str, expression: str, seen: frozenset = frozenset()) -> Router | None:
        """The router *expression* names in *rel*: its own, one imported, or ``module.router``."""
        if (rel, expression) in seen:
            return None
        seen = seen | {(rel, expression)}
        head, _, attribute = expression.partition(".")
        here = self._file(rel)
        if not attribute and head in here.routers:
            return rel, head
        if head not in here.imports:
            return None
        module, name = here.imports[head]
        if attribute:
            target = self._module_file(posixpath.join(module, name))
            return self._router(target, attribute, seen) if target else None
        target = self._module_file(module)
        return self._router(target, name, seen) if target else None

    def _children(self) -> dict[Router, list[tuple[Router, str | None, frozenset[str]]]]:
        found = defaultdict(list)
        for rel in sorted(self._known):
            if rel == APP_FACTORY or "include_router" not in self._tree.text(rel):
                continue
            for include in self._file(rel).includes:
                parent, child = self._router(rel, include.parent), self._router(rel, include.child)
                if parent and child:
                    found[parent].append((child, include.prefix, include.gates))
                elif include.parent != "app":
                    self.unplaced.add(f"{rel}: includes {include.child}")
        return found

    def _registered(self) -> list[tuple[str, str, str]]:
        """``(registry file, module or variable, prefix)`` for every registry entry."""
        found = []
        for rel in sorted(f for f in self._known if f.startswith(f"{REGISTRY}/")):
            source = code_text(self._tree.text(rel), name=rel, strip_trailing=True)  # comments hid two entries
            for match in router_prefixes.ROUTER_CONFIG_ENTRY_RE.finditer(source):
                found.append((rel, match.group("mod") or match.group("var"), match.group("prefix")))
        return found

    def _roots(self) -> list[tuple[Router, str]]:
        """``(router, mount)`` for every router the application takes itself."""
        roots = []
        for rel, named, prefix in self._registered():
            if "." in named:
                file = self._module_file(posixpath.join(BACKEND, *named.split(".")))
                router = self._router(file, "router") if file else None
            else:
                router = self._router(rel, named)
            if router:
                roots.append((router, f"/api{prefix.rstrip('/')}"))
            else:
                self.unplaced.add(f"{rel}: {named}")
        if APP_FACTORY in self._known:
            for name, prefix in router_prefixes.include_router_prefixes(self._tree.text(APP_FACTORY)):
                router = self._router(APP_FACTORY, name)
                if router:
                    roots.append((router, prefix))
        return roots

    def _walk(self, router: Router, mount: str, outer: frozenset[str], children: dict, chain: frozenset) -> None:
        """Record the routes of *router* mounted at *mount*, then those of every router it includes."""
        rel, variable = router
        own, gates = self._file(rel).routers.get(variable, ("", frozenset()))
        if own is None:
            self.unplaced.add(f"{rel}: the prefix of {variable} is not written out")
            return
        self.mounts[router].add(mount)
        served, gates = f"{mount}{own.rstrip('/')}", gates | outer
        for name, verb, path, declared in self._file(rel).routes:
            if name == variable:
                self.handlers.append(Handler(verb, f"{served}{path}", declared | gates))
        for child, prefix, included in children.get(router, []):
            if prefix is None:
                self.unplaced.add(f"{rel}: an include of {child[0]} with a prefix that is not written out")
            elif child not in chain:
                self._walk(child, f"{served}{prefix}", gates | included, children, chain | {router})

    def _handed_application(self) -> None:
        """``@app.get`` in a module that is handed the application rather than building one."""
        for rel in sorted(self._known):
            if "@app." not in self._tree.text(rel):
                continue
            here = self._file(rel)
            if "app" in here.constants:
                continue
            self.handlers += [Handler(verb, path, gates) for name, verb, path, gates in here.routes if name == "app"]
