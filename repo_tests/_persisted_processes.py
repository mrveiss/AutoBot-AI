# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The ``process <path>:<name>`` concepts of ``_persisted_concepts``, which states what counts (#17450)."""

from __future__ import annotations

import ast
import re
from typing import Iterator

from repo_tests._persisted_syntax import _assignments, _Functions, _last_name, _Module

_CONTAINERS = frozenset(
    "dict list set deque OrderedDict defaultdict Counter WeakValueDictionary WeakKeyDictionary WeakSet "
    "Queue LifoQueue PriorityQueue".split()
)
_INSERTS = frozenset("add append appendleft update setdefault extend insert put put_nowait".split())
_SINGLETON_HELPERS = frozenset(
    "lazy_singleton lazy_optional_singleton async_lazy_singleton gated_registry_singleton".split()
)
_CACHES = frozenset({"cache", "lru_cache"})
_LOCKS = frozenset("Lock RLock Semaphore BoundedSemaphore Condition".split())
_REGISTERS = re.compile(r"_?register(_|$)")
#: Calls whose result may sit beside a lock and be lost with it: when it was made, and on which loop.
_LOCK_METADATA = frozenset("time monotonic perf_counter get_running_loop get_event_loop".split())
_Comprehensions = (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)
#: What has names of its own, so what it binds does not shadow anything around it.
_Scopes = (*_Functions, ast.Lambda, ast.ClassDef, *_Comprehensions)

#: An ``=`` that binds a container: ``= {``, ``= [``, ``= deque(``.
_HELD_TEXT = re.compile(rf"=[\s(\\]*(?:\{{|\[|(?:[\w.]+\.)?(?:{'|'.join(sorted(_CONTAINERS))}|field)\b)")
#: Where something is written into: ``[``, ``.append(``, ``+=``.
_FILL_TEXT = re.compile(rf"\[|\.\s*(?:{'|'.join(sorted(_INSERTS))})\s*\(|[+\-*|&^]=")


def _is_container(value: ast.expr) -> bool:
    if isinstance(value, (ast.Dict, ast.List, ast.Set, ast.DictComp, ast.ListComp, ast.SetComp)):
        return True
    if not isinstance(value, ast.Call):
        return False
    if _last_name(value.func) == "field":
        return any(k.arg == "default_factory" and _last_name(k.value) in _CONTAINERS for k in value.keywords)
    return _last_name(value.func) in _CONTAINERS


def _filled(nodes: list[ast.AST]) -> Iterator[tuple[str, ast.expr | None]]:
    """``(dotted name, value)`` of every entry a function's *nodes* put into a container."""
    stored = {
        id(target): node.value
        for node in nodes
        if isinstance(node, (ast.Assign, ast.AnnAssign))
        for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
    }
    for node in nodes:
        holder, value = None, None
        if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store):
            holder, value = node.value, stored.get(id(node))
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in _INSERTS:
            holder, value = node.func.value, node.args[-1] if node.args else None
        elif isinstance(node, ast.AugAssign):
            holder, value = node.target, node.value
        while isinstance(holder, ast.Subscript):
            holder = holder.value
        if isinstance(holder, ast.Name):
            yield holder.id, value
        elif isinstance(holder, ast.Attribute) and isinstance(holder.value, ast.Name):
            yield f"{holder.value.id}.{holder.attr}", value


def _local_names(nodes: list[ast.AST]) -> set[str]:
    """Names a function's *nodes* bind for itself, which therefore do not mean the module's."""
    declared = {name for n in nodes if isinstance(n, ast.Global) for name in n.names}
    bound = {n.id for n in nodes if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
    bound |= {n.arg for n in nodes if isinstance(n, ast.arg)}
    return bound - declared


def _instantiated(module: _Module) -> set[str]:
    """Names of classes this module keeps one instance of."""
    values = [value for _, value in _assignments(iter(module.tree.body))]
    for _, function, nodes in module.functions:
        shared = {name for n in nodes if isinstance(n, ast.Global) for name in n.names}
        values += [v for t, v in _assignments(iter(nodes)) if _last_name(t) in shared]
        if _CACHES & {_last_name(getattr(d, "func", d)) for d in function.decorator_list}:
            values += [n.value for n in nodes if isinstance(n, ast.Return) and n.value is not None]
    calls = [c for value in values for c in ast.walk(value) if isinstance(c, ast.Call)]
    for node in module.nodes:
        if isinstance(node, ast.Call) and _last_name(node.func) in _SINGLETON_HELPERS:
            calls.append(node)
    names = {_last_name(c.func) for c in calls}
    for call in calls:
        if _last_name(call.func) in _SINGLETON_HELPERS:
            names |= {_last_name(n) for arg in call.args for n in ast.walk(arg)}
    return names


def _class_containers(node: ast.ClassDef, single: bool) -> set[str]:
    """Attribute names of the containers *node* keeps across calls."""
    body = list(_assignments(_in_suites(node.body)))
    decorators = {_last_name(getattr(d, "func", d)) for d in node.decorator_list}
    per_instance = "dataclass" in decorators or any(_last_name(b) == "BaseModel" for b in node.bases)
    held = set()
    for target, value in body:
        is_field = isinstance(value, ast.Call) and _last_name(value.func) == "field"
        if _is_container(value) and (single if per_instance or is_field else True):
            held.add(_last_name(target))
    if single:
        methods = [f for f in _in_suites(node.body, definitions=True) if isinstance(f, _Functions)]
        inits = [f for f in methods if f.name == "__init__"]
        for target, value in (pair for f in inits for pair in _assignments(ast.walk(f))):
            if isinstance(target, ast.Attribute) and _is_container(value):
                held.add(target.attr)
    return held


#: One insertion: the store it lands in, the filling function, whether the value is a lock.
_Fill = tuple[str, str, bool]


def _is_lock(value: ast.expr | None, local: dict) -> bool:
    """A lock, or a tuple of locks and lock metadata: a record that only sits beside a lock is no lock."""
    if isinstance(value, ast.Name):
        value = local.get(value.id)
    parts = value.elts if isinstance(value, ast.Tuple) else [value]
    parts = [local.get(p.id, p) if isinstance(p, ast.Name) else p for p in parts]
    locks = [p for p in parts if isinstance(p, ast.Call) and _last_name(p.func) in _LOCKS]
    return bool(locks) and all(p in locks or _is_lock_metadata(p) for p in parts)


def _is_lock_metadata(value: ast.expr) -> bool:
    if isinstance(value, ast.Call):
        return _last_name(value.func) in _LOCK_METADATA
    return isinstance(value, ast.Constant)


def _fills_of(qualname: str, nodes: list[ast.AST], around: dict | None = None) -> Iterator[_Fill]:
    local = {**(around or {}), **{t.id: v for t, v in _assignments(iter(nodes)) if isinstance(t, ast.Name)}}
    for dotted, value in _filled(nodes):
        yield dotted, qualname, _is_lock(value, local)


def _in_suites(statements: list[ast.stmt], definitions: bool = False) -> Iterator[ast.stmt]:
    """*statements* and those of every block they hold, never a function's or a class's body.

    With *definitions*, the ``def`` and ``class`` statements themselves are among them.
    """
    for node in statements:
        if isinstance(node, (*_Functions, ast.ClassDef)):
            if definitions:
                yield node
            continue
        yield node
        blocks = [getattr(node, name, []) for name in ("body", "orelse", "finalbody")]
        blocks += [part.body for part in [*getattr(node, "handlers", []), *getattr(node, "cases", [])]]
        for block in blocks:
            yield from _in_suites(block, definitions)


def _scope_nodes(module: _Module, scope: ast.AST) -> tuple[list[ast.AST], list[ast.AST]]:
    """The nodes of *scope* itself, and the scopes written directly inside it."""
    own, inner = [scope], []
    for node in own:
        for child in module.children(node):
            (inner if isinstance(child, _Scopes) else own).append(child)
    return own, inner


def _scope_fills(
    module: _Module, scope: ast.AST, qualname: str, held: set[str], visible: set[str], around: dict
) -> Iterator[_Fill]:
    """Fills of the module's *held* containers in *scope* and inside it, read scope by scope.

    *visible* are the names that still mean the module's where *scope* is written, and *around* is
    what the enclosing functions bound, which is where a lock may have been made.
    """
    own, inner = _scope_nodes(module, scope)
    walrus = [n for c in inner if isinstance(c, _Comprehensions) for n in module.walk(c)]
    walrus = [n.target for n in walrus if isinstance(n, ast.NamedExpr)]  # binds here, not in the comprehension
    declared = {name for n in own if isinstance(n, ast.Global) for name in n.names}
    seen = (visible - _local_names([*own, *walrus])) | (declared & held)
    yield from (fill for fill in _fills_of(qualname, own, around) if fill[0] in seen)
    bound = {**around, **{t.id: v for t, v in _assignments(iter(own)) if isinstance(t, ast.Name)}}
    if isinstance(scope, ast.ClassDef):  # a class body's names are not seen by what is written inside it
        seen, bound = visible, around
    for child in inner:
        named = isinstance(child, (*_Functions, ast.ClassDef))
        inside = f"{qualname}.{child.name}" if named else qualname
        yield from _scope_fills(module, child, inside, held, seen, bound)


def _module_fills(module: _Module) -> Iterator[_Fill]:
    body = _assignments(_in_suites(module.tree.body))
    held = {t.id for t, v in body if isinstance(t, ast.Name) and _is_container(v)}
    for qualname, function, _ in module.outermost if held else []:
        yield from _scope_fills(module, function, qualname, held, held, {})


def _class_fills(module: _Module) -> Iterator[_Fill]:
    singles = _instantiated(module) if module.classes else set()
    for node in module.classes:
        kept = _assignments(_in_suites(node.body))
        single = node.name in singles or any(_last_name(t) == "_instance" for t, _ in kept)
        held = _class_containers(node, single)
        if not held:
            continue
        inside = {id(n) for n in module.walk(node) if isinstance(n, _Functions)}
        for qualname, function, nodes in module.functions:
            owners = ("self", "cls", node.name) if id(function) in inside else (node.name,)
            for dotted, _, lock in _fills_of(qualname, nodes):
                owner, _, attr = dotted.partition(".")
                if owner in owners and attr in held:
                    yield f"{node.name}.{attr}", qualname, lock


def _store_of(holder: ast.expr, owner: str) -> str:
    """The store *holder* names inside class *owner*: ``name``, or ``Class.attr``."""
    if isinstance(holder, ast.Attribute) and isinstance(holder.value, ast.Name):
        base = holder.value.id
        return f"{owner if base in ('self', 'cls') else base}.{holder.attr}"
    return _last_name(holder)


def _task_sets(module: _Module) -> set[str]:
    """Stores that only hold a task until it is done."""
    held_in = {id(n): c.name for c in module.classes for n in module.walk(c)}
    return {
        _store_of(arg.value, held_in.get(id(node), ""))
        for node in module.nodes
        if isinstance(node, ast.Call) and _last_name(node.func) == "add_done_callback"
        for arg in node.args
        if isinstance(arg, ast.Attribute) and arg.attr == "discard"
    }


def _run_at_import(module: _Module) -> set[str]:
    """Functions this module runs while it is imported and never calls from inside a function."""
    own = {_last_name(t) for t, _ in _assignments(iter(module.tree.body))}
    own |= {n.name for n in module.tree.body if isinstance(n, (*_Functions, ast.ClassDef))}
    top = [n for n in module.tree.body if not isinstance(n, (*_Functions, ast.ClassDef))]
    uses: list[ast.expr] = [n for statement in top for n in module.walk(statement) if isinstance(n, ast.Call)]
    uses += [d for n in module.nodes if isinstance(n, (*_Functions, ast.ClassDef)) for d in n.decorator_list]
    ran = set()
    for use in uses:
        called = use.func if isinstance(use, ast.Call) else use
        if isinstance(called, ast.Name) or (isinstance(called, ast.Attribute) and _last_name(called.value) in own):
            ran.add(_last_name(called))
    later = {_last_name(n.func) for _, _, nodes in module.functions for n in nodes if isinstance(n, ast.Call)}
    return ran - later


def _around(module: _Module, qualname: str) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    """The function at *qualname* and every function it is written inside (a class is not one)."""
    return [f for name, f, _ in module.functions if qualname == name or qualname.startswith(f"{name}.")]


def _is_registry(module: _Module, qualname: str, imported: set[str]) -> bool:
    """Whether the filler at *qualname* runs at import, or is a ``register*`` that is handed a class."""
    for function in _around(module, qualname):
        if function.name in imported:
            return True
        if _REGISTERS.match(function.name):
            inner = [f for f in module.walk(function) if isinstance(f, _Functions)]
            annotations = [a.annotation for f in inner for a in (*f.args.args, *f.args.kwonlyargs) if a.annotation]
            if any("type[" in ast.unparse(annotation).lower() for annotation in annotations):
                return True
    return False


def _process_concepts(module: _Module, path: str) -> set[str]:
    stores: dict[str, list[tuple[str, bool]]] = {}
    for store, qualname, lock in [*_module_fills(module), *_class_fills(module)]:
        stores.setdefault(store, []).append((qualname, lock))
    if not stores:
        return set()
    tasks, imported = _task_sets(module), _run_at_import(module)
    found = set()
    for store, fills in stores.items():
        registry = all(_is_registry(module, qualname, imported) for qualname, _ in fills)
        if store not in tasks and not registry and not all(lock for _, lock in fills):
            found.add(f"process {path}:{store}")
    return found


def _bound_names(source: str) -> set[str] | None:
    """Words on the line left of each container binding; None when a binding's target is on an earlier line."""
    names: set[str] = set()
    for match in _HELD_TEXT.finditer(source):
        line = source[source.rfind("\n", 0, match.start()) + 1 : match.start()]
        words = re.findall(r"[A-Za-z_]\w*", line)
        if not words or line.count("]") > line.count("["):
            return None
        names.update(words)
    return names - {"self", "cls"}


def _may_hold_state(source: str) -> bool:
    """Whether *source* binds a container to a name that it also writes into."""
    names = _bound_names(source)
    if not names:
        return names is None
    for match in _FILL_TEXT.finditer(source):
        end = match.start()
        while end and source[end - 1].isspace():
            end -= 1
        start = end
        while start and (source[start - 1].isalnum() or source[start - 1] == "_"):
            start -= 1
        if source[start:end] in names:
            return True
    return False
