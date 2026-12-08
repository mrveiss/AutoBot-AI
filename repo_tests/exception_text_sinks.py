# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Detector for exception text reaching a client-visible sink (#17601), used by the ratchet test.

Standard library only, so a second derivation can load it without the repo's test machinery.

**What a site is.** Inside an ``except ... as NAME`` body, an expression that *carries* the exception's text
reaches one of four sinks:

* ``HTTPException`` -- the ``detail=`` keyword or the second positional argument;
* a response class -- ``JSONResponse``/``Response``/``PlainTextResponse``/``HTMLResponse``/``ORJSONResponse``/
  ``UJSONResponse``/``StreamingResponse``: the first positional argument or ``content=``;
* ``return-dict`` -- a ``return`` of a dict literal, a ``dict(...)`` call, or a name assigned one, holding a carrying
  value;
* ``ws-send`` -- ``<anything>.send_json(...)``/``.send_text(...)`` with a carrying argument.

**What carries the text.** The bare name, ``str``/``repr``/``ascii``/``format`` of it, an f-string or ``%``/``+``
concatenation or ``.format``/``.join`` containing it, ``NAME.args``/``.message``/``.msg``/``.reason``/``.strerror``/
``.detail`` and a subscript of those, a container (dict, list, tuple) holding a carrying value, and any local name
assigned from a carrying expression in the same except body (taint through intermediate variables, to a fixpoint).
``type(NAME)`` and ``NAME.__class__`` are the class, not the text, and do not carry.

**What it cannot see.** A helper that receives the exception as a parameter (``_err(e)``) -- the call result is assumed
clean, and the helper's own body is not followed; text that never touched the bound name (``traceback.format_exc()``,
``sys.exc_info()``); a handler without ``as NAME``; the exception stored on ``self``/a global and read later; a pydantic
model or ``raise_catalog_error(additional_context=...)`` fed the text; a plain-string ``return``; text returned from a
nested function defined inside the handler.

**The key.** ``path::qualified function::sink::hash`` -- the hash is the first 8 hex digits of sha1 over the
whitespace-normalised source text of the carrying expression (not ``ast.unparse``, whose output moves between Python
versions), so a key survives edits elsewhere in the file and disappears only when the site is fixed. Two sites in
one function with the same sink and expression get ``#2``, ``#3``.
"""

from __future__ import annotations

import ast
import hashlib

_TEXT_ATTRS = frozenset({"args", "message", "msg", "reason", "strerror", "detail"})
_TEXT_FUNCS = frozenset({"str", "repr", "ascii", "format"})
_TEXT_METHODS = frozenset({"format", "join", "strip", "lstrip", "rstrip", "lower", "upper", "title", "replace"})
_RESPONSES = frozenset(
    {"JSONResponse", "Response", "PlainTextResponse", "HTMLResponse", "ORJSONResponse", "UJSONResponse",
     "StreamingResponse"}
)  # fmt: skip
_WS_SENDS = frozenset({"send_json", "send_text"})


def carries(node: ast.AST | None, tainted: set[str]) -> bool:
    """Whether *node* evaluates to something containing the text of a name in *tainted*."""
    if node is None or isinstance(node, ast.Constant):
        return False
    if isinstance(node, ast.Name):
        return node.id in tainted
    if isinstance(node, ast.JoinedStr):
        return any(carries(v, tainted) for v in node.values)
    if isinstance(node, (ast.FormattedValue, ast.Await, ast.Starred)):
        return carries(node.value, tainted)
    if isinstance(node, ast.BinOp):
        return carries(node.left, tainted) or carries(node.right, tainted)
    if isinstance(node, ast.BoolOp):
        return any(carries(v, tainted) for v in node.values)
    if isinstance(node, ast.IfExp):
        return carries(node.body, tainted) or carries(node.orelse, tainted)
    if isinstance(node, ast.Attribute):
        return node.attr in _TEXT_ATTRS and carries(node.value, tainted)
    if isinstance(node, ast.Subscript):
        return carries(node.value, tainted)
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return any(carries(v, tainted) for v in node.elts)
    if isinstance(node, ast.Dict):
        return any(carries(v, tainted) for v in [*node.values, *(k for k in node.keys if k is not None)])
    if isinstance(node, ast.Call):
        return _call_carries(node, tainted)
    return False


def _call_carries(call: ast.Call, tainted: set[str]) -> bool:
    args = [*call.args, *(k.value for k in call.keywords)]
    func = call.func
    if isinstance(func, ast.Name) and func.id in _TEXT_FUNCS | {"dict", "list", "tuple"}:
        return any(carries(a, tainted) for a in args)
    if isinstance(func, ast.Attribute) and func.attr in _TEXT_METHODS:
        return carries(func.value, tainted) or any(carries(a, tainted) for a in args)
    return False


def _is_dict_value(node: ast.AST | None, dict_names: set[str]) -> bool:
    if isinstance(node, ast.Dict):
        return True
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "dict":
        return True
    return isinstance(node, ast.Name) and node.id in dict_names


def _callee(call: ast.Call) -> str:
    func = call.func
    return func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""


def _taint(handler: ast.ExceptHandler) -> tuple[set[str], set[str]]:
    """Names (and the subset holding dicts) assigned from the exception text in the handler body, to a fixpoint."""
    tainted, dict_names = {handler.name}, set()
    assigns = [n for stmt in handler.body for n in ast.walk(stmt) if isinstance(n, (ast.Assign, ast.AnnAssign))]
    changed = True
    while changed:
        changed = False
        for node in assigns:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            value = node.value
            if not carries(value, tainted):
                continue
            for target in targets:
                if isinstance(target, ast.Name) and target.id not in tainted:
                    tainted.add(target.id)
                    changed = True
                if isinstance(target, ast.Name) and _is_dict_value(value, dict_names):
                    dict_names.add(target.id)
    return tainted, dict_names


def _sinks(stmt: ast.stmt, tainted: set[str], dict_names: set[str]) -> list[tuple[str, ast.AST, ast.AST]]:
    """``(sink kind, node, carrying expression)`` for every sink under *stmt* fed the exception text."""
    found: list[tuple[str, ast.AST, ast.AST]] = []
    for node in ast.walk(stmt):
        if isinstance(node, ast.Return) and _is_dict_value(node.value, dict_names) and carries(node.value, tainted):
            found.append(("return-dict", node, node.value))
        elif isinstance(node, ast.Call):
            name = _callee(node)
            if name == "HTTPException":
                exprs = [k.value for k in node.keywords if k.arg == "detail"] + node.args[1:2]
            elif name in _RESPONSES:
                exprs = [k.value for k in node.keywords if k.arg == "content"] + node.args[:1]
            elif name in _WS_SENDS and isinstance(node.func, ast.Attribute):
                exprs = [*node.args, *(k.value for k in node.keywords)]
            else:
                continue
            kind = "ws-send" if name in _WS_SENDS else name
            found.extend((kind, node, e) for e in exprs if carries(e, tainted))
    return found


class _Walker(ast.NodeVisitor):
    def __init__(self, source: str) -> None:
        self.source = source
        self.scope: list[str] = []
        self.sites: dict[int, tuple[str, str, str]] = {}  # id(sink node) -> (function, kind, expr)

    def _enter(self, node: ast.AST, name: str) -> None:
        self.scope.append(name)
        self.generic_visit(node)
        self.scope.pop()

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._enter(node, node.name)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._enter(node, node.name)

    visit_AsyncFunctionDef = visit_FunctionDef  # noqa: N815

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.name:
            tainted, dict_names = _taint(node)
            function = ".".join(self.scope) or "<module>"
            for stmt in node.body:
                for kind, sink, expr in _sinks(stmt, tainted, dict_names):
                    self.sites.setdefault(id(sink), (function, kind, ast.get_source_segment(self.source, expr) or ""))
        self.generic_visit(node)


def find_sites(path: str, source: str) -> list[str]:
    """The site keys in *source*, in source order; raises ``SyntaxError`` on unparsable text."""
    walker = _Walker(source)
    walker.visit(ast.parse(source))
    seen: dict[str, int] = {}
    keys: list[str] = []
    for function, kind, expr in walker.sites.values():
        normalised = " ".join(expr.split()).encode("utf-8")
        digest = hashlib.sha1(normalised, usedforsecurity=False).hexdigest()[:8]
        base = f"{path}::{function}::{kind}::{digest}"
        seen[base] = seen.get(base, 0) + 1
        keys.append(base if seen[base] == 1 else f"{base}#{seen[base]}")
    return keys
