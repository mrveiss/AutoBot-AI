# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Scope-aware AST reads for the route-order mount-helper reader (#23533).

Split out of ``route_order`` to stay under the file-size ceiling; pure functions over ``ast``, no I/O.
"""

from __future__ import annotations

import ast
from typing import Dict, Iterable, List, Optional, Tuple

from autobot_shared.ast_own_scope import scope_nodes

FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)


def enclosing_functions(tree: ast.AST) -> Dict[int, ast.AST]:
    """``id(call)`` -> the innermost function def that contains the call (an explicit stack: no recursion limit)."""
    out: Dict[int, ast.AST] = {}
    stack: List[Tuple[ast.AST, Optional[ast.AST]]] = [(tree, None)]
    while stack:
        node, fn = stack.pop()
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.Call) and fn is not None:
                out[id(child)] = fn
            stack.append((child, child if isinstance(child, FUNCS) else fn))
    return out


def handoffs(tree: ast.AST, dotted: str) -> list:
    """``(callee expr, first arg name, enclosing function key, its first parameter, dotted)`` per ``f(name, ...)``."""
    owner = enclosing_functions(tree)
    out = []
    for n in ast.walk(tree):
        if not (isinstance(n, ast.Call) and n.args and isinstance(n.args[0], ast.Name)):
            continue
        fn = owner.get(id(n))
        first = fn.args.args[0].arg if fn is not None and fn.args.args else None  # type: ignore[attr-defined]
        key = (dotted, fn.name) if fn is not None else None  # type: ignore[attr-defined]
        out.append((n.func, n.args[0].id, key, first, dotted))
    return out


def rebinds(fn: ast.AST, param: str) -> bool:
    """Whether the def *fn* shadows *param*: its own parameter, or an assignment to it in its own scope."""
    args = fn.args  # type: ignore[attr-defined]
    names = {a.arg for a in [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg] if a}
    stores = {n.id for n in scope_nodes(fn) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
    return param in names or param in stores


def closures(fn: ast.AST, param: str) -> Dict[str, ast.AST]:
    """Defs nested directly in *fn* that capture *param* instead of rebinding it, by name."""
    return {n.name: n for n in scope_nodes(fn) if isinstance(n, FUNCS) and not rebinds(n, param)}


def app_mount_calls(tree: ast.AST, param: str = "app", closures: Iterable[str] = ()) -> List[ast.Call]:
    """Calls in *tree*'s own scope that include a router on *param*, hand it to a helper, or call a closure, by line."""
    calls = []
    for n in scope_nodes(tree, enter=(ast.ClassDef,)):
        if not isinstance(n, ast.Call):
            continue
        mounts = (
            n.args
            and isinstance(n.func, ast.Attribute)
            and n.func.attr == "include_router"
            and isinstance(n.func.value, ast.Name)
            and n.func.value.id == param
        )
        helper = (
            bool(n.args) and isinstance(n.func, ast.Name) and isinstance(n.args[0], ast.Name) and n.args[0].id == param
        )
        closure = isinstance(n.func, ast.Name) and n.func.id in closures
        if mounts or helper or closure:
            calls.append(n)
    return sorted(calls, key=lambda c: c.lineno)


def local_defs(fn: ast.AST) -> Dict[str, ast.AST]:
    """Every def nested directly in *fn*, by name (a closure, or a def that takes its own app parameter)."""
    nodes = scope_nodes(fn)
    return {n.name: n for n in nodes if isinstance(n, FUNCS)}  # type: ignore[attr-defined]


def _mounts_on(node: ast.AST, param: str) -> bool:
    """Whether anything inside *node*, nested bodies included, includes a router on *param*."""
    return any(
        isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "include_router"
        and isinstance(n.func.value, ast.Name)
        and n.func.value.id == param
        for n in ast.walk(node)
    )


def _parameters(fn: ast.AST) -> List[str]:
    args = fn.args  # type: ignore[attr-defined]
    return [a.arg for a in [*args.posonlyargs, *args.args, *args.kwonlyargs]]


def _lambda_mounts(node: ast.AST, param: str) -> bool:
    """Whether a lambda mounts on *param*, or on an app it takes itself (``lambda app: app.include_router(...)``).

    Only its body counts: its defaults run around it, where `app_mount_calls` follows them.
    """
    return any(_mounts_on(node.body, name) for name in {param, *_parameters(node)})  # type: ignore[attr-defined]


def _method_mounts(cls: ast.AST, param: str) -> List[int]:
    """Lines of the defs in a class body that mount on the *param* of the scope around the class (#23578).

    Only the def's body counts: its defaults and decorators run around it, where `app_mount_calls` follows them.
    """
    methods = (n for n in scope_nodes(cls) if isinstance(n, FUNCS))
    return [n.lineno for n in methods if not rebinds(n, param) and any(_mounts_on(part, param) for part in n.body)]


def unfollowed_mounts(fn: ast.AST, param: str, defs: Dict[str, ast.AST]) -> List[int]:
    """Lines of mounts on *param* in *fn* that the call-order read cannot follow.

    A lambda that mounts, a method that mounts, and a closure that mounts but is referenced other than by being
    called (passed on, assigned), are reported by the caller, never dropped.
    """
    called = {id(n.func) for n in scope_nodes(fn, enter=(ast.ClassDef,)) if isinstance(n, ast.Call)}
    lines = []
    for n in scope_nodes(fn, enter=(ast.ClassDef,)):
        if isinstance(n, ast.Lambda) and _lambda_mounts(n, param):
            lines.append(n.lineno)
        elif isinstance(n, ast.ClassDef):
            lines.extend(_method_mounts(n, param))
        elif isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and id(n) not in called:
            target = defs.get(n.id)
            if target is not None and not rebinds(target, param) and _mounts_on(target, param):
                lines.append(target.lineno)  # type: ignore[attr-defined]
    return lines
