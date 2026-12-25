# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one walker over the nodes of a single Python scope (#23553).

Guards and lint rules ask "what does THIS scope run or bind?". ``ast.walk`` answers for every
nested scope too, and each private copy of a narrower walk disagreed about which scopes are nested.

**Nested scopes** are :data:`SCOPE_NODES`: ``def``, ``async def``, ``lambda`` and ``class``.

**What is yielded**, in source order (depth first, a node before its children):

* The root is NOT yielded; a caller that wants it chains it in front.
* A caller that judges each def by itself, header included, uses :func:`owned_nodes`.
* For a ``def`` / ``lambda`` root: its parameters (``ast.arg``) and its body. For a ``class`` root:
  its body. For any other root (a module, a statement): all of its children.
* A nested scope met on the way: the node itself (it binds a name here), then the parts Python
  evaluates in the ENCLOSING scope -- decorators, defaults, parameter and return annotations,
  class bases and keywords (:func:`enclosing_parts`). Not its parameters or body.
* So a root's own decorators, defaults, annotations and bases are not its own: they are yielded by
  the walk of the scope around it.
* PEP 695 type parameters are not yielded: they are evaluated in an annotation scope of their own.

**Comprehensions are entered.** Their calls run where they are written. Their targets are NOT
bindings of this scope, so a caller collecting bound names removes
:func:`comprehension_target_ids`.

**``enter``** names nested scope types to walk completely, for a caller that asks what runs as part
of this scope: ``ast.Lambda`` (a ``key=lambda`` runs where it is passed) and ``ast.ClassDef`` (a
class body runs when the ``class`` statement does). Without it their bindings and calls are theirs.

Stdlib only. It lives here and not in ``tools/lint`` because the backend's test helpers use it too, and in
that tree ``tools`` names the backend's own package.
"""

from __future__ import annotations

import ast
from itertools import chain
from typing import Iterable, Iterator

SCOPE_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)

_ScopeNode = ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda | ast.ClassDef
_Enter = tuple[type[ast.AST], ...]


def _parameters(args: ast.arguments) -> list[ast.arg]:
    every = [*args.posonlyargs, *args.args, args.vararg, *args.kwonlyargs, args.kwarg]
    return [arg for arg in every if arg is not None]


def enclosing_parts(scope: _ScopeNode) -> list[ast.AST]:
    """The parts of a def, lambda or class that the scope AROUND it evaluates."""
    parts: list[ast.AST] = list(getattr(scope, "decorator_list", []))
    if isinstance(scope, ast.ClassDef):
        return parts + scope.bases + [keyword.value for keyword in scope.keywords]
    args = scope.args
    parts += args.defaults + [default for default in args.kw_defaults if default is not None]
    if not isinstance(scope, ast.Lambda):
        parts += [arg.annotation for arg in _parameters(args) if arg.annotation is not None]
        parts += [scope.returns] if scope.returns is not None else []
    return parts


def _walk(nodes: Iterable[ast.AST], enter: _Enter, headers: bool) -> Iterator[ast.AST]:
    """The traversal; without *headers* a nested def's enclosing parts are left to the def itself."""
    stack = list(nodes)[::-1]
    while stack:
        node = stack.pop()
        yield node
        if isinstance(node, SCOPE_NODES) and not isinstance(node, enter):
            left_to_it = not headers and isinstance(node, _DEFS)
            children = [] if left_to_it else enclosing_parts(node)
        else:
            children = list(ast.iter_child_nodes(node))
        stack.extend(children[::-1])


def _scope(scope: ast.AST, enter: _Enter, headers: bool) -> Iterator[ast.AST]:
    if not isinstance(scope, SCOPE_NODES):
        return _walk(ast.iter_child_nodes(scope), enter, headers)
    params: list[ast.arg] = [] if isinstance(scope, ast.ClassDef) else _parameters(scope.args)
    body = [scope.body] if isinstance(scope, ast.Lambda) else scope.body
    return chain(params, _walk(body, enter, headers))


def block_nodes(nodes: Iterable[ast.AST], *, enter: _Enter = ()) -> Iterator[ast.AST]:
    """*nodes* (a statement list, say) and everything under them that belongs to the current scope."""
    return _walk(nodes, enter, headers=True)


def scope_nodes(scope: ast.AST, *, enter: _Enter = ()) -> Iterator[ast.AST]:
    """Every node of *scope*'s own scope; the module docstring is the contract."""
    return _scope(scope, enter, headers=True)


def owned_nodes(scope: ast.AST, *, enter: _Enter = ()) -> Iterator[ast.AST]:
    """For a caller that judges every def by itself: a def's own header goes with that def.

    A def yields its :func:`enclosing_parts` and then its scope. A nested def is yielded without
    its parts, here and from a module or class, so no node is judged twice. It differs from
    :func:`scope_nodes` only in who a decorator, default or annotation is attributed to.
    """
    header = enclosing_parts(scope) if isinstance(scope, _DEFS) else []
    return chain(_walk(header, enter, headers=False), _scope(scope, enter, headers=False))


def comprehension_target_ids(nodes: Iterable[ast.AST]) -> set[int]:
    """``id()`` of every node inside a comprehension target among *nodes*: bound in the comprehension only."""
    loops = (node for node in nodes if isinstance(node, ast.comprehension))
    return {id(part) for loop in loops for part in ast.walk(loop.target)}
