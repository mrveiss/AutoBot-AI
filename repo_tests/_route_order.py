# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The routes of an app IN REGISTRATION ORDER, read from source alone (#18720).

Starlette matches a request against routes in the order they were registered and the first FULL match
wins. A ``{param}`` (or ``{x:path}``) route registered before a literal route of the same method
therefore captures the literal's requests, and the literal handler never runs. Nothing in the suite saw
this: a per-router test mounts one router, and ``mount_graph`` / ``router_routes`` answer *which* routes
exist, not *in what order* the app tries them.

This module is the order-preserving read. It never imports the app (importing the backend pulls in the
whole service stack), so it reads source with ``ast`` and is blind to what only exists at runtime:

* routes added by a loop or a computed path -- counted in :attr:`RouteOrder.unresolved`, never dropped;
* ``include_router`` calls whose receiver or child is not a plain imported name;
* a router mounted with a non-literal ``prefix=``.

``add_api_route``, loop-built routes and computed prefixes are tracked by #19033: enumerate from the real
router objects. A ``@router.websocket`` route is read as method ``WEBSOCKET``, so it only ever collides with
another WebSocket route.

Ordering rules it models, each matching how FastAPI builds the list:

* a router's own decorators in source order (``@router.api_route`` expands to one route per literal
  method), then the routers included into it (``X.include_router(Y)`` anywhere in the tree), in file
  then line order -- the includes run after the defining module;
* a registry/``main.py`` mount appends that router's whole flattened list at that point.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from repo_tests import _route_order_scope as reads

from autobot_shared.testfile_names import is_test_filename
from tools.lint import _parse_cache as parse_cache

__all__ = ["OrderedRoute", "RouteOrder", "shadowed_literals"]

_VERBS = ("get", "post", "put", "patch", "delete", "head", "options", "api_route", "websocket")
_SKIP_PARTS = frozenset({"tests", "node_modules", ".venv", "venv", "__pycache__", "migrations"})
Key = Tuple[str, str]


@dataclass(frozen=True)
class OrderedRoute:
    """One HTTP route as the app would try it: position in the list is registration order."""

    method: str
    path: str
    site: str


@dataclass
class _Module:
    is_package: bool
    imports: Dict[str, Key] = field(default_factory=dict)
    prefixes: Dict[str, str] = field(default_factory=dict)
    routes: Dict[str, List[Tuple[int, str, str]]] = field(default_factory=dict)


def _const_str(node: Optional[ast.AST]) -> Optional[str]:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _kwarg(call: ast.Call, name: str) -> Optional[ast.AST]:
    return next((kw.value for kw in call.keywords if kw.arg == name), None)


def is_test_path(path: Path) -> bool:
    return is_test_filename(path.name, include_js=False) or bool(_SKIP_PARTS & set(path.parts))


class RouteOrder:
    """Parse once per module; resolve router keys and flatten them in registration order."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.unresolved: List[str] = []
        self.parsed: List[str] = []
        self._modules: Dict[str, Optional[_Module]] = {}
        self._includes: Optional[Dict[Key, List[Tuple[Key, str]]]] = None
        self._helpers: Optional[set] = None

    # -- module loading ---------------------------------------------------------------------------

    def module_file(self, dotted: str) -> Optional[Path]:
        stem = self.root.joinpath(*dotted.split("."))
        for candidate in (stem.with_suffix(".py"), stem / "__init__.py"):
            if candidate.is_file():
                return candidate
        return None

    def load(self, dotted: str) -> Optional[_Module]:
        if dotted not in self._modules:
            self._modules[dotted] = self._parse(dotted)
        return self._modules[dotted]

    def _parse(self, dotted: str) -> Optional[_Module]:
        path = self.module_file(dotted)
        if path is None:
            return None
        try:
            tree = parse_cache.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            self.unresolved.append(f"{dotted}: unparseable")
            return None
        mod = _Module(is_package=path.name == "__init__.py")
        self.parsed.append(path.relative_to(self.root).as_posix())
        _collect_imports(tree, dotted, mod)
        _collect_routers(tree, mod)
        _collect_routes(tree, dotted, mod, self.unresolved)
        return mod

    # -- identity ---------------------------------------------------------------------------------

    def canon(self, dotted: str, name: str) -> Optional[Key]:
        """The ``(module, var)`` that actually defines router *name* as seen from *dotted*."""
        for _ in range(6):
            mod = self.load(dotted)
            if mod is None:
                return None
            if name in mod.prefixes:
                return (dotted, name)
            if name not in mod.imports:
                return None
            dotted, name = mod.imports[name]
        return None

    def canon_expr(self, dotted: str, expr: ast.expr) -> Optional[Key]:
        """:meth:`canon` for ``router`` or ``imported_module.router``."""
        if isinstance(expr, ast.Name):
            return self.canon(dotted, expr.id)
        mod = self.load(dotted)
        if not (isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name) and mod):
            return None
        base, name = mod.imports.get(expr.value.id, ("", ""))
        return self.canon(f"{base}.{name}", expr.attr) if base else None

    # -- includes ---------------------------------------------------------------------------------

    def includes(self) -> Dict[Key, List[Tuple[Key, str]]]:
        """parent key -> [(child key, include prefix)], in file then line order."""
        if self._includes is None:
            found: Dict[Key, List[Tuple[Key, str]]] = {}
            for path in sorted(self.root.rglob("*.py")):
                if not is_test_path(path.relative_to(self.root)):
                    self._scan_includes(path, found)
            self._includes = found
        return self._includes

    def _scan_includes(self, path: Path, found: Dict[Key, List[Tuple[Key, str]]]) -> None:
        text = path.read_text(encoding="utf-8", errors="replace")
        if ".include_router(" not in text:
            return
        dotted = _dotted(path.relative_to(self.root))
        tree = parse_cache.parse(text)
        calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and _is_include(n)]
        owner = reads.enclosing_functions(tree)
        for call in sorted(calls, key=lambda c: c.lineno):
            parent, child = call.func.value.id, call.args[0]  # type: ignore[attr-defined]
            pkey, ckey = self.canon(dotted, parent), self.canon_expr(dotted, child)
            if parent == "app" or (pkey is None and self._is_helper_app(owner.get(id(call)), parent, dotted)):
                continue  # the FastAPI app itself, mounted by the caller in registration order
            if pkey is None or ckey is None:
                self.unresolved.append(f"{dotted}:{call.lineno} include_router({ast.unparse(child)}) unresolved")
                continue
            found.setdefault(pkey, []).append((ckey, _const_str(_kwarg(call, "prefix")) or ""))

    def _is_helper_app(self, fn: Optional[ast.AST], name: str, dotted: str) -> bool:
        """Whether *name* is the app parameter of *fn*, a function the app is handed to (a mount helper)."""
        if fn is None or not fn.args.args or fn.args.args[0].arg != name:  # type: ignore[attr-defined]
            return False
        return (dotted, fn.name) in self._helper_ids()  # type: ignore[attr-defined]

    def _helper_ids(self) -> set:
        """``(defining module, name)`` of functions some non-test file calls with the app, or a helper's app parameter.

        A callee is resolved to the module that defines it, so an unrelated ``def mount`` elsewhere is not a helper.
        """
        if self._helpers is None:
            handoffs: list = []
            for path in sorted(self.root.rglob("*.py")):
                if not is_test_path(path.relative_to(self.root)):
                    tree = parse_cache.parse(path.read_text(encoding="utf-8", errors="replace"))
                    handoffs.extend(reads.handoffs(tree, _dotted(path.relative_to(self.root))))
            ids: set = set()
            memo: Dict[Tuple[str, str], Optional[Key]] = {}
            grown = True
            while grown:  # a helper may hand its own app parameter on to the next one
                grown = False
                for func, arg, fn_key, first, dotted in handoffs:
                    if not (arg == "app" or (fn_key in ids and arg == first)):
                        continue
                    key = memo.setdefault((dotted, ast.unparse(func)), _function_key(self, dotted, func))
                    if key is not None and key not in ids:
                        ids.add(key)
                        grown = True
            self._helpers = ids
        return self._helpers

    # -- flattening -------------------------------------------------------------------------------

    def flatten(self, key: Key, _seen: Tuple[Key, ...] = ()) -> List[OrderedRoute]:
        """Routes of router *key*, own prefix applied, own decorators then included routers."""
        mod = self.load(key[0])
        if mod is None or key in _seen:
            return []
        prefix = mod.prefixes[key[1]]
        out = [
            OrderedRoute(method, _join(prefix, path), f"{key[0]}:{line}")
            for line, method, path in sorted(mod.routes.get(key[1], []))
        ]
        for child, inc_prefix in self.includes().get(key, []):
            for route in self.flatten(child, _seen + (key,)):
                out.append(OrderedRoute(route.method, _join(prefix, inc_prefix, route.path), route.site))
        return out

    def mount(self, key: Key, prefix: str) -> List[OrderedRoute]:
        """*key* mounted on the app at *prefix*."""
        return [OrderedRoute(r.method, _join(prefix, r.path), r.site) for r in self.flatten(key)]


def _join(*parts: str) -> str:
    joined = "".join(parts)
    while "//" in joined:
        joined = joined.replace("//", "/")
    return joined


def _dotted(rel: Path) -> str:
    parts = list(rel.with_suffix("").parts)
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _is_include(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "include_router"
        and isinstance(node.func.value, ast.Name)
        and bool(node.args)
        and isinstance(node.args[0], (ast.Name, ast.Attribute))
    )


def _collect_imports(tree: ast.AST, dotted: str, mod: _Module) -> None:
    package = dotted if mod.is_package else dotted.rpartition(".")[0]
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        base = node.module or ""
        if node.level:
            anchor = package.split(".") if package else []
            anchor = anchor[: len(anchor) - (node.level - 1)] if node.level > 1 else anchor
            base = ".".join(anchor + ([node.module] if node.module else []))
        for alias in node.names:
            mod.imports[alias.asname or alias.name] = (base, alias.name)


def _collect_routers(tree: ast.AST, mod: _Module) -> None:
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)):
            continue
        func = node.value.func
        if getattr(func, "id", getattr(func, "attr", "")) != "APIRouter":
            continue
        prefix = _const_str(_kwarg(node.value, "prefix")) or ""
        for target in node.targets:
            if isinstance(target, ast.Name):
                mod.prefixes[target.id] = prefix


def _route_methods(dec: ast.Call, verb: str) -> Optional[List[str]]:
    """The HTTP methods one route decorator declares; ``None`` when ``api_route``'s are not literal."""
    if verb != "api_route":
        return [verb.upper()]
    methods = _kwarg(dec, "methods")
    if methods is None:
        return ["GET"]  # FastAPI's APIRouter.api_route default when ``methods=`` is omitted
    names = [_const_str(e) for e in methods.elts] if isinstance(methods, (ast.List, ast.Tuple, ast.Set)) else []
    literal = [n.upper() for n in names if n is not None]
    return literal if literal and len(literal) == len(names) else None


def _decorator_routes(func: ast.AST, mod: _Module) -> Iterable[Tuple[str, int, Optional[List[str]], Optional[str]]]:
    for dec in getattr(func, "decorator_list", []):
        if not (isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute)):
            continue
        owner = dec.func.value
        if not (isinstance(owner, ast.Name) and owner.id in mod.prefixes and dec.func.attr in _VERBS):
            continue
        arg = dec.args[0] if dec.args else _kwarg(dec, "path")
        yield owner.id, dec.lineno, _route_methods(dec, dec.func.attr), _const_str(arg)


def _collect_routes(tree: ast.AST, dotted: str, mod: _Module, unresolved: List[str]) -> None:
    for node in ast.walk(tree):
        for var, line, methods, path in _decorator_routes(node, mod):
            if path is None or methods is None:
                unresolved.append(f"{dotted}:{line} non-literal route path or methods")
                continue
            for method in methods:
                mod.routes.setdefault(var, []).append((line, method, path))


# -- the two apps -------------------------------------------------------------------------------------

#: ``load_optional_routers`` order after ``load_core_routers`` (initialization/routers.py).
BACKEND_REGISTRIES = (
    "core_routers",
    "analytics_routers",
    "terminal_routers",
    "monitoring_routers",
    "integration_routers",
    "feature_routers",
    "mcp_routers",
)


def _registry_entry(elts: List[ast.expr]) -> Optional[Tuple[ast.expr, str, str]]:
    """``(module-or-router expr, attr, prefix)`` for one registry tuple, else ``None``."""
    if len(elts) < 4:
        return None
    five = len(elts) >= 5 and _const_str(elts[1]) is not None and _const_str(elts[2]) is not None
    attr, prefix = (_const_str(elts[1]), _const_str(elts[2])) if five else ("router", _const_str(elts[1]))
    return (elts[0], attr or "router", prefix) if prefix is not None else None


def backend_routes(order: RouteOrder) -> List[OrderedRoute]:
    """The backend app's routes, in the order ``app_factory._register_routers`` includes them."""
    out: List[OrderedRoute] = []
    for name in BACKEND_REGISTRIES:
        dotted = f"initialization.router_registry.{name}"
        path = order.module_file(dotted)
        if path is None:
            order.unresolved.append(f"{dotted}: registry missing")
            continue
        tree = parse_cache.parse(path.read_text(encoding="utf-8"))
        tuples = sorted((n for n in ast.walk(tree) if isinstance(n, ast.Tuple)), key=lambda n: (n.lineno, n.col_offset))
        for node in tuples:
            entry = _registry_entry(node.elts)
            if entry is not None:
                out.extend(_mount_entry(order, dotted, *entry))
    return out


def _mount_entry(order: RouteOrder, registry: str, head: ast.expr, attr: str, prefix: str) -> List[OrderedRoute]:
    module = _const_str(head)
    key = order.canon(module, attr) if module else None
    if module is None and isinstance(head, ast.Name):
        key = order.canon(registry, head.id)
    if key is None:
        if module is not None or isinstance(head, ast.Name):
            order.unresolved.append(f"{registry}: registry entry {module or getattr(head, 'id', '?')} unresolved")
        return []
    return order.mount(key, f"/api{prefix}")


_FUNCS = reads.FUNCS
#: How many helpers may hand the app to another helper before the chain is reported, not followed.
_MAX_HELPER_DEPTH = 4


def _function_key(order: RouteOrder, dotted: str, func: ast.expr) -> Optional[Key]:
    """``(defining module, name)`` of the function a call to *func* from *dotted* means; None if not in the tree."""
    target: Optional[Key] = None
    if isinstance(func, ast.Name):
        target = _callee(order, dotted, func.id)
    elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        parsed = _tree_of(order, dotted)
        imported = _imports_of(parsed[0], dotted, parsed[1]).get(func.value.id) if parsed else None
        if imported:
            target = (".".join(p for p in imported if p), func.attr)
    found = _find_function(order, *target) if target else None
    if found is None and isinstance(func, ast.Name):
        return _nested_key(order, dotted, func.id)
    return (found[0], found[1].name) if found else None  # type: ignore[attr-defined]


def _nested_key(order: RouteOrder, dotted: str, name: str) -> Optional[Key]:
    """``(module, name)`` when *name* is a def nested somewhere in *dotted*: a local helper the app is handed to."""
    parsed = _tree_of(order, dotted)
    nested = parsed is not None and any(isinstance(n, _FUNCS) and n.name == name for n in ast.walk(parsed[0]))
    return (dotted, name) if nested else None


def _tree_of(order: RouteOrder, dotted: str) -> Optional[Tuple[ast.Module, bool]]:
    """The parsed module and whether it is a package: from the SLM tree, else from the repo root beside it."""
    path = order.module_file(dotted) or RouteOrder(order.root.parent).module_file(dotted)
    if path is None:
        return None
    return parse_cache.parse(path.read_text(encoding="utf-8")), path.name == "__init__.py"


def _imports_of(tree: ast.Module, dotted: str, is_package: bool) -> Dict[str, Key]:
    mod = _Module(is_package=is_package)
    _collect_imports(tree, dotted, mod)
    return mod.imports


def _find_function(order: RouteOrder, module: str, func: str) -> Optional[Tuple[str, ast.AST]]:
    """``(defining module, def)`` of *func*, following re-exports; None when it cannot be found."""
    for _ in range(6):
        parsed = _tree_of(order, module)
        if parsed is None:
            return None
        tree, is_package = parsed
        found = next((n for n in tree.body if isinstance(n, _FUNCS) and n.name == func), None)
        if found is not None:
            return module, found
        target = _imports_of(tree, module, is_package).get(func)
        if target is None:
            return None
        module, func = target
    return None


def _callee(order: RouteOrder, module: str, name: str) -> Optional[Key]:
    """``(module, function name)`` a call to *name* from *module* means: imported, or defined there; None if neither."""
    parsed = _tree_of(order, module)
    if parsed is None:
        return None
    tree, is_package = parsed
    if any(isinstance(n, _FUNCS) and n.name == name for n in tree.body):
        return module, name
    return _imports_of(tree, module, is_package).get(name)


def _helper_mounts(order: RouteOrder, module: str, call: ast.Call, depth: int = 0) -> List[Tuple[Key, str]]:
    """What the helper called by *call* (in *module*) mounts, in its own line order: ``(router key, prefix)``.

    The helper takes the app as its first parameter and includes plain imported names on it with a literal prefix
    (``api/node_service_mounts.py``); helpers it hands the app to are followed up to ``_MAX_HELPER_DEPTH``. A name
    *module* neither imports nor defines mounts nothing. Everything else that cannot be read is reported in
    ``order.unresolved``, never read as empty.
    """
    name = call.func.id  # type: ignore[attr-defined]
    target = _callee(order, module, name)
    if target is None:
        return []
    site = f"{module}:{call.lineno} mount helper {name}"
    found = _find_function(order, *target)
    # Deliberate: a callee from a module outside the repo is reported, not skipped (a false red beats a silent empty).
    if found is None or not found[1].args.args:  # type: ignore[attr-defined]
        order.unresolved.append(f"{site} unresolved")
        return []
    fmodule, fn = found
    if depth >= _MAX_HELPER_DEPTH:
        order.unresolved.append(f"{site} nested deeper than {_MAX_HELPER_DEPTH}")
        return []
    return _expand(order, fmodule, fn, fn.args.args[0].arg, depth)  # type: ignore[attr-defined]


def _expand(order: RouteOrder, module: str, fn: ast.AST, param: str, depth: int) -> List[Tuple[Key, str]]:
    """*fn*'s mounts in call order: a local def expands where it is called, an uncalled one mounts nothing.

    A mount that cannot be followed (a lambda, a def passed on) is reported in ``order.unresolved``.
    """
    defs = reads.local_defs(fn)
    closures = {n: d for n, d in defs.items() if not reads.rebinds(d, param)}
    for line in reads.unfollowed_mounts(fn, param, defs):
        order.unresolved.append(f"{module}:{line} mount inside nested def/lambda not followed")
    out: List[Tuple[Key, str]] = []
    for inner in reads.app_mount_calls(fn, param, closures):
        target = defs.get(inner.func.id) if isinstance(inner.func, ast.Name) else None
        if target is None:
            out.extend(_helper_step(order, module, inner, depth))
        else:
            out.extend(_expand_local(order, module, inner, target, param, depth))
    return out


def _expand_local(
    order: RouteOrder, module: str, call: ast.Call, target: ast.AST, param: str, depth: int
) -> List[Tuple[Key, str]]:
    """Follow a call to a def nested in the current scope: a closure, or one the app is handed to."""
    name = call.func.id  # type: ignore[attr-defined]
    if depth >= _MAX_HELPER_DEPTH:
        order.unresolved.append(f"{module}:{call.lineno} {name} nested deeper than {_MAX_HELPER_DEPTH}")
        return []
    args = target.args.args  # type: ignore[attr-defined]
    if call.args and isinstance(call.args[0], ast.Name) and call.args[0].id == param and args:
        return _expand(order, module, target, args[0].arg, depth + 1)  # the app is handed on
    if not reads.rebinds(target, param):
        return _expand(order, module, target, param, depth + 1)  # a closure over the app
    order.unresolved.append(f"{module}:{call.lineno} mount inside nested def/lambda not followed")
    return []


def _helper_step(order: RouteOrder, module: str, call: ast.Call, depth: int) -> List[Tuple[Key, str]]:
    """One statement of a helper: a nested helper call is followed; an ``include_router`` is read."""
    if isinstance(call.func, ast.Name):
        return _helper_mounts(order, module, call, depth + 1)
    site = f"{module}:{call.lineno} include_router"
    key = order.canon(module, call.args[0].id) if isinstance(call.args[0], ast.Name) else None
    if key is None:
        order.unresolved.append(f"{site} unresolved")
        return []
    prefix = _kwarg(call, "prefix")
    if prefix is not None and _const_str(prefix) is None:
        order.unresolved.append(f"{site} prefix {ast.unparse(prefix)} is not a literal")
        return []
    return [(key, _const_str(prefix) or "")]


def slm_routes(order: RouteOrder) -> List[OrderedRoute]:
    """The SLM app's routes, in ``main.py``'s ``app.include_router`` order (a mount helper expands in place)."""
    path = order.module_file("main")
    if path is None:
        order.unresolved.append("main: missing")
        return []
    tree = parse_cache.parse(path.read_text(encoding="utf-8"))
    out: List[OrderedRoute] = []
    for key, prefix in _expand(order, "main", tree, "app", 0):
        out.extend(order.mount(key, prefix))
    return out


# -- the check ----------------------------------------------------------------------------------------


_PARAM = re.compile(r"\{([^}:]+)(:[^}]+)?\}")


def sample_url(path: str) -> str:
    """A concrete URL the route *path* serves: ``{x}`` -> ``x``, ``{x:path}`` -> ``x/y``."""
    return _PARAM.sub(lambda m: "x/y" if m.group(2) == ":path" else "x", path)


def shadowed_literals(routes: List[OrderedRoute]) -> List[Tuple[OrderedRoute, OrderedRoute]]:
    """``(route, earlier route)`` for every route whose URL a prior same-method route already takes.

    A literal is tested as-is; a param route through :func:`sample_url`, so a ``{x:path}``
    swallowing a later ``{x:path}/audit`` (#18720's a2a and vnc-proxy shapes) is caught by the
    walk, not only by pinned cases. The match is Starlette's own compiled regex, anchored. Same
    method only: a different method is a partial match and Starlette keeps looking. An earlier
    route with the identical path is a duplicate registration, not a shadow (#17325's job).
    """
    from starlette.routing import compile_path

    seen: Dict[str, List[Tuple[OrderedRoute, object]]] = {}
    registered: set = set()
    hits: List[Tuple[OrderedRoute, OrderedRoute]] = []
    for route in routes:
        if (route.method, route.path) in registered:  # a repeat: its first registration already answered
            continue
        registered.add((route.method, route.path))
        earlier = seen.setdefault(route.method, [])
        url = sample_url(route.path) if "{" in route.path else route.path
        for prior, regex in earlier:
            if regex.match(url):  # type: ignore[attr-defined]
                hits.append((route, prior))
                break
        earlier.append((route, compile_path(route.path)[0]))
    return hits
