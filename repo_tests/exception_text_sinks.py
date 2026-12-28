# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Detector for exception text reaching a client-visible sink (#17601), used by the ratchet test.

Standard library only, so a second derivation can load it without the repo's test machinery.

**What a site is.** Inside an ``except ... as NAME`` body, an expression that *carries* the exception's text
reaches one of these sinks:

* ``HTTPException`` (also ``fastapi.HTTPException``) -- the ``detail=`` keyword or the second positional argument;
* a response class -- ``JSONResponse``/``Response``/``PlainTextResponse``/``HTMLResponse``/``ORJSONResponse``/
  ``UJSONResponse``/``StreamingResponse``: the first positional argument or ``content=``;
* ``return-dict`` -- a ``return`` of a dict literal or ``dict(...)`` call holding a carrying value, or of a local
  dict that was assigned one or had a carrying value stored into it (``out["error"] = str(e)``; ``return out``);
* ``ws-send`` -- ``send_json``/``send_text``/``send_bytes`` (a method, or a module wrapper such as ``_send_json``)
  with a carrying argument;
* ``ws-close`` / ``WebSocketException`` -- ``<anything>.close(...)`` / ``WebSocketException(...)`` with a carrying
  ``reason=`` or second positional argument.

**What carries the text.** The bare name, ``str``/``repr``/``ascii``/``format`` of it, an f-string or ``%``/``+``
concatenation or ``.format``/``.join``/``.encode``/``.__str__()``... containing it, ``NAME.args``/``.message``/
``.msg``/``.reason``/``.strerror``/``.detail`` and a subscript of those, a container (dict, list, tuple) holding a
carrying value, a walrus (``(m := str(e))``), and any local name assigned from a carrying expression in the same
except body -- plain, augmented (``msg += str(e)``), tuple-unpacked or walrus -- to a fixpoint. ``type(NAME)`` and
``NAME.__class__`` are the class, not the text, and do not carry.

**What it cannot see (declared).** A helper that receives the exception as a parameter (``_err(e)``,
``safe_http_detail(e, ...)``, ``user_facing_detail(e)``) -- the call result is assumed clean and the helper's own
body is not followed; text that never touched the bound name (``traceback.format_exc()``, ``sys.exc_info()``); a
handler without ``as NAME``; the exception stored on ``self``/a global and read later; an attribute written on a
returned object (``ctx.error = str(e); return ctx``) -- only subscript stores into a dict are followed; a store
through a method (``out.update({...})``, ``items.append(str(e))``); a pydantic model or
``raise_catalog_error(additional_context=...)`` fed the text; a plain-string ``return``; text returned from a nested
function defined inside the handler; a ``yield``-ed or SSE-framed string.

**The key.** ``path::qualified function::sink::hash`` -- the hash is the first 8 hex digits of sha1 over the
whitespace-normalised source text of the *carrying sub-expressions* only (the tainted values of a dict or call, in
source order, joined by `` ; ``), not the whole dict or argument and not ``ast.unparse`` (whose output moves between
Python versions), so a key survives edits to the non-carrying keys and to the rest of the file and disappears only
when the site is fixed. Sites are ordered by the sink's source position (line, then column); two sites in one
function with the same sink and text get ``#2``, ``#3`` in that order.
"""

from __future__ import annotations

import ast
import hashlib

from tools.lint import _parse_cache as parse_cache

_TEXT_ATTRS = frozenset({"args", "message", "msg", "reason", "strerror", "detail"})
_TEXT_FUNCS = frozenset({"str", "repr", "ascii", "format"})
_TEXT_METHODS = frozenset(
    {"format", "join", "strip", "lstrip", "rstrip", "lower", "upper", "title", "replace", "encode", "decode",
     "__str__", "__repr__"}
)  # fmt: skip
_RESPONSES = frozenset(
    {"JSONResponse", "Response", "PlainTextResponse", "HTMLResponse", "ORJSONResponse", "UJSONResponse",
     "StreamingResponse"}
)  # fmt: skip
_WS_SENDS = frozenset({"send_json", "send_text", "send_bytes"})


def carries(node: ast.AST | None, tainted: set[str]) -> bool:
    """Whether *node* evaluates to something containing the text of a name in *tainted*."""
    if node is None or isinstance(node, ast.Constant):
        return False
    if isinstance(node, ast.Name):
        return node.id in tainted
    if isinstance(node, ast.JoinedStr):
        return any(carries(v, tainted) for v in node.values)
    if isinstance(node, (ast.FormattedValue, ast.Await, ast.Starred, ast.NamedExpr)):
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


def _is_dict_literal(node: ast.AST | None) -> bool:
    return isinstance(node, ast.Dict) or (
        isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "dict"
    )


def _callee(call: ast.Call) -> str:
    func = call.func
    return func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""


def _leaves(node: ast.AST, tainted: set[str]) -> list[ast.AST]:
    """The carrying sub-expressions of *node*: the carrying values of a container literal (recursively), else *node*."""
    if isinstance(node, ast.Dict):
        items = [*node.values, *(k for k in node.keys if k is not None)]
    elif isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        items = node.elts
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {"dict", "list", "tuple"}:
        items = [*node.args, *(k.value for k in node.keywords)]
    else:
        return [node]
    return [leaf for item in items if carries(item, tainted) for leaf in _leaves(item, tainted)]


def _base_name(target: ast.AST) -> str | None:
    """The local a target writes into: ``out`` for ``out`` and ``out["k"]``; none for a member (``obj.k``)."""
    while isinstance(target, ast.Subscript):
        target = target.value
    return target.id if isinstance(target, ast.Name) else None


def _flat_targets(node: ast.AST) -> list[ast.AST]:
    """The leaf targets of an assignment, tuples unpacked. Reads a copy: the AST is shared through ``parse_cache``."""
    raw = list(node.targets) if isinstance(node, ast.Assign) else [node.target]
    flat: list[ast.AST] = []
    while raw:
        item = raw.pop()
        if isinstance(item, (ast.Tuple, ast.List)):
            raw.extend(item.elts)
        else:
            flat.append(item)
    return flat


def _absorb(node: ast.AST, tainted: set[str], parts: dict[str, dict[int, ast.AST]]) -> bool:
    """Taint the targets of one assignment-like *node* fed the text; record what a dict local holds. True if new."""
    value = node.value
    if value is None or not carries(value, tainted):
        return False
    changed = False
    for target in _flat_targets(node):
        name = _base_name(target)
        if name is None:
            continue
        if name not in tainted:
            tainted.add(name)
            changed = True
        if isinstance(target, ast.Name) and not _is_dict_literal(value):
            continue
        held = parts.setdefault(name, {})
        for leaf in _leaves(value, tainted):
            changed = changed or id(leaf) not in held
            held[id(leaf)] = leaf
    return changed


def _taint(handler: ast.ExceptHandler) -> tuple[set[str], dict[str, dict[int, ast.AST]]]:
    """Names assigned from the exception text in the handler body (and what dict locals hold), to a fixpoint."""
    tainted: set[str] = {handler.name}
    parts: dict[str, dict[int, ast.AST]] = {}
    kinds = (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.NamedExpr)
    assigns = [n for stmt in handler.body for n in ast.walk(stmt) if isinstance(n, kinds)]
    while any([_absorb(node, tainted, parts) for node in assigns]):
        pass
    return tainted, parts


def _expr_leaves(expr: ast.AST, tainted: set[str], parts: dict[str, dict[int, ast.AST]]) -> list[ast.AST]:
    if isinstance(expr, ast.Name) and parts.get(expr.id):
        return list(parts[expr.id].values())
    return _leaves(expr, tainted)


def _return_leaves(value: ast.AST | None, tainted: set[str], parts: dict[str, dict[int, ast.AST]]) -> list[ast.AST]:
    """What a ``return`` hands the client: a dict literal or a dict local, holding the text; else nothing."""
    if isinstance(value, ast.Name):
        return list(parts.get(value.id, {}).values())
    if _is_dict_literal(value) and carries(value, tainted):
        return _leaves(value, tainted)
    return []


def _call_sink(node: ast.Call) -> tuple[str, list[ast.AST]] | None:
    """``(sink kind, argument expressions that reach the client)`` for a sink call, else None."""
    name = _callee(node)
    kw = {k.arg: k.value for k in node.keywords}
    attr = isinstance(node.func, ast.Attribute)
    if name == "HTTPException":
        return name, [*([kw["detail"]] if "detail" in kw else []), *node.args[1:2]]
    if name == "WebSocketException" or (name == "close" and attr):
        return ("ws-close" if attr else name), [*([kw["reason"]] if "reason" in kw else []), *node.args[1:2]]
    if name in _RESPONSES:
        return name, [*([kw["content"]] if "content" in kw else []), *node.args[:1]]
    if name.lstrip("_") in _WS_SENDS:
        return "ws-send", [*node.args, *kw.values()]
    return None


def _sinks(stmt: ast.stmt, tainted: set[str], parts: dict[str, dict[int, ast.AST]]) -> list[tuple[str, ast.AST, list]]:
    """``(sink kind, node, carrying leaves)`` for every sink under *stmt* fed the exception text."""
    found: list[tuple[str, ast.AST, list]] = []
    for node in ast.walk(stmt):
        if isinstance(node, ast.Return):
            leaves = _return_leaves(node.value, tainted, parts)
            if leaves:
                found.append(("return-dict", node, leaves))
        elif isinstance(node, ast.Call) and (sink := _call_sink(node)):
            kind, exprs = sink
            leaves = [leaf for e in exprs if carries(e, tainted) for leaf in _expr_leaves(e, tainted, parts)]
            if leaves:
                found.append((kind, node, leaves))
    return found


class _Walker(ast.NodeVisitor):
    def __init__(self, source: str) -> None:
        self.source = source
        self.scope: list[str] = []
        self.sites: dict[int, tuple[int, int, str, str, str]] = {}  # id(sink) -> (line, col, function, kind, text)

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
            tainted, parts = _taint(node)
            function = ".".join(self.scope) or "<module>"
            for stmt in node.body:
                for kind, sink, leaves in _sinks(stmt, tainted, parts):
                    self.sites.setdefault(id(sink), (sink.lineno, sink.col_offset, function, kind, self._text(leaves)))
        self.generic_visit(node)

    def _text(self, leaves: list[ast.AST]) -> str:
        """The carrying leaves in source order, whitespace-normalised and joined: what the key hashes."""
        ordered = sorted({id(n): n for n in leaves}.values(), key=lambda n: (n.lineno, n.col_offset))
        return " ; ".join(" ".join((ast.get_source_segment(self.source, n) or "").split()) for n in ordered)


def find_sites(path: str, source: str) -> list[str]:
    """The site keys in *source*, in source order; raises ``SyntaxError`` on unparsable text."""
    walker = _Walker(source)
    walker.visit(parse_cache.parse(source))
    seen: dict[str, int] = {}
    keys: list[str] = []
    for _line, _col, function, kind, text in sorted(walker.sites.values(), key=lambda site: site[:2]):
        digest = hashlib.sha1(text.encode("utf-8"), usedforsecurity=False).hexdigest()[:8]
        base = f"{path}::{function}::{kind}::{digest}"
        seen[base] = seen.get(base, 0) + 1
        keys.append(base if seen[base] == 1 else f"{base}#{seen[base]}")
    return keys
