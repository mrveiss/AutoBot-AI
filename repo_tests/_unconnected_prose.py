# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A call site is not a path that is merely mentioned (#21366).

``_unconnected_routes.other_callers`` reads every quoted ``/api/...`` in a production file as a call to
that route. In a Python file that is wrong whenever the string is a *message*: a hint telling an operator
to ``POST /api/knowledge_base/index/code`` (``impact.py``, then ``code_graph_queries.py``) marked the route
connected for as long as the sentence existed, and wired nothing.

:func:`blank_mentions` returns a source with every MENTION blanked, so the caller scan reads only call sites.
It reads ``.py`` and ``.py.j2`` (a Jinja template is parsed as-is, then with ``{{ }}`` / ``{% %}`` neutralised);
shell, YAML, TypeScript and the like are unchanged, as is source that does not parse. A string piece is a
mention when it holds the path AND whitespace-separated words, names no URL base (``://``) or ``curl``/``wget``,
and is one of

* a docstring (the first statement of a module, class or function);
* an argument of a ``logger``/``log``/``warn``/``error``/``exception`` call, of an exception constructor
  (``HTTPException(detail=...)``) or of a ``raise``;
* a message: three or more words and no code marker (``<``, ``>``, ``${``, ``=>``, ``{{``, a newline), as in
  ``HINT = "index the source (POST /api/x)"`` or the ``"message"`` of a response body; or
* a bare path constant (``HINT_PATH = "/api/x"``) whose every use is inside such prose, so the constant
  exists only to be printed.

The words are only a necessary condition: a literal handed to a client (``client.get("/api/x?q=a b")``), a code
template (the JS a Python string serves: it has markup and newlines), a constant a client uses, one used inside
a call within an f-string interpolation (``f"returned {client.post(PATH).status_code}"``), one in an f-string a
client call consumes (``client.get(f"{PATH}?q=hello world")``), or one glued to a base (``f"{base}/api/x"``)
is a call and keeps counting.

KNOWN GAPS: a constant printed in prose in one module and imported by another that sends requests is
read in each file alone (the importer's use is not followed); a prose literal that also carries a real
URL base stays a call; a ``#`` comment is not blanked and still counts as a caller (reading comments
would surface routes this gate has never measured without them); a three-word-or-longer literal bound to a
variable and only later handed to a client (a raw request line such as ``"GET /api/x HTTP/1.1"``) reads as a
message and is blanked, because ``"POST /api/x first"`` hints have the same shape and only the later use differs.
"""

from __future__ import annotations

import ast
import re

from tools.lint import _parse_cache as parse_cache
from tools.lint._comment_syntax import blank_jinja_comments

_URL_OR_COMMAND = re.compile(r"://|\b(?:curl|wget)\b")

#: Call names that send a request: an f-string handed to one of these is a target, not a message.
_CLIENT_CALLS = frozenset(
    {"get", "post", "put", "patch", "delete", "head", "options", "request", "stream", "send", "fetch", "urlopen"}
    | {"websocket_connect", "ws_connect", "create_connection", "open_url"}
)


def _is_prose(value: str) -> bool:
    """A string holding the path next to other words, with no URL base or ``curl`` to make it a call."""
    return "/api/" in value and bool(value.strip().split()[1:]) and not _URL_OR_COMMAND.search(value)


def _parents(tree: ast.Module) -> dict[ast.AST, ast.AST]:
    return {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}


_DOC_OWNERS = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
_REPORT_CALLS = frozenset({"debug", "info", "warning", "warn", "error", "exception", "critical", "fatal", "log"})
_CODE_MARKER = re.compile(r"[<>\n]|\$\{|=>|\{\{")
_PASS_THROUGH = (ast.BinOp, ast.Tuple, ast.keyword, ast.JoinedStr, ast.FormattedValue)


def _is_docstring(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> bool:
    expr = parents.get(node)
    owner = parents.get(expr)
    return isinstance(expr, ast.Expr) and isinstance(owner, _DOC_OWNERS) and owner.body[0] is expr


def _argument_of(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> ast.AST | None:
    """The ``Call`` or ``Raise`` that *node* is an argument of, climbing through ``%``/``+``, tuples and keywords."""
    while isinstance(parents.get(node), _PASS_THROUGH):
        node = parents[node]
    parent = parents.get(node)
    if isinstance(parent, ast.Call) and node is not parent.func:
        return parent
    return parent if isinstance(parent, ast.Raise) else None


def _is_report_call(call: ast.AST | None) -> bool:
    """Whether *call* writes a message: a ``raise``, a logger call, or an exception constructor."""
    if isinstance(call, ast.Raise):
        return True
    name = _call_name(call) if isinstance(call, ast.Call) else ""
    return name in _REPORT_CALLS or name.endswith(("Error", "Exception", "Warning"))


def _is_message_text(value: str) -> bool:
    """Three or more words and no code marker: a sentence, not markup or a request target."""
    return len(value.split()) >= 3 and not _CODE_MARKER.search(value)


def _is_prose_piece(piece: ast.Constant, parents: dict[ast.AST, ast.AST]) -> bool:
    """Whether a string piece with the path and words in it is a docstring, a logged/raised text or a message."""
    if not _is_prose(piece.value):
        return False
    if _is_docstring(piece, parents):
        return True
    whole = piece
    while isinstance(parents.get(whole), (ast.JoinedStr, ast.FormattedValue)):
        whole = parents[whole]
    call = _argument_of(whole, parents)
    if isinstance(call, ast.Call) and _call_name(call) in _CLIENT_CALLS:
        return False
    return _is_report_call(call) or _is_message_text(_literal_text(whole))


def _literal_text(node: ast.AST) -> str:
    """The text of a whole literal: an f-string's parts joined, each placeholder read as one word."""
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else " x " for v in node.values)
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else ""


def _prose_pieces(tree: ast.Module, parents: dict[ast.AST, ast.AST]) -> list[ast.Constant]:
    """Every string constant (a whole literal or an f-string text part) that is prose about a path."""
    return [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and _is_prose_piece(n, parents)
    ]


def _call_name(call: ast.Call) -> str:
    func = call.func
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")


def _consumed_by_client(joined: ast.JoinedStr, parents: dict[ast.AST, ast.AST]) -> bool:
    """Whether a client call (``client.get(f"...")``, ``url=f"..."``) takes the formatted string as an argument."""
    call = _argument_of(joined, parents)
    return isinstance(call, ast.Call) and _call_name(call) in _CLIENT_CALLS


def _in_prose_fstring(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> bool:
    """Whether *node* is only being printed: directly interpolated into a prose f-string no client consumes.

    A call between the name and the f-string (``{client.post(PATH).status_code}``) is a use of the name by that
    call, and an f-string a client call consumes is a request target: neither is a message (#22435).
    """
    parent = node
    while parent in parents and not isinstance(parent, ast.JoinedStr):
        parent = parents[parent]
        if isinstance(parent, ast.Call):
            return False
    if not isinstance(parent, ast.JoinedStr) or _consumed_by_client(parent, parents):
        return False
    words = " ".join(p.value for p in parent.values if isinstance(p, ast.Constant) and isinstance(p.value, str))
    return len(words.split()) >= 2 and not _URL_OR_COMMAND.search(words)


def _printed_only_constants(tree: ast.Module, parents: dict[ast.AST, ast.AST]) -> list[ast.Constant]:
    """Bare ``NAME = "/api/..."`` constants whose every load is inside a prose f-string (and that have one)."""
    loads: dict[str, list[ast.Name]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            loads.setdefault(node.id, []).append(node)
    found = []
    for node in ast.walk(tree):
        value = getattr(node, "value", None)
        is_path = isinstance(value, ast.Constant) and isinstance(value.value, str) and value.value.startswith("/api/")
        if not (isinstance(node, ast.Assign) and is_path and not _is_prose(value.value)):
            continue
        uses = [u for t in node.targets if isinstance(t, ast.Name) for u in loads.get(t.id, [])]
        if uses and all(_in_prose_fstring(u, parents) for u in uses):
            found.append(value)
    return found


def _blank(text: str, nodes: list[ast.Constant]) -> str:
    """*text* with each node's source span replaced by spaces, keeping every line and column where it was."""
    lines = [line.encode("utf-8") for line in text.split("\n")]
    for n in nodes:
        for row in range(n.lineno, n.end_lineno + 1):
            line = lines[row - 1]
            start = n.col_offset if row == n.lineno else 0
            end = n.end_col_offset if row == n.end_lineno else len(line)
            lines[row - 1] = line[:start] + b" " * (end - start) + line[end:]
    return "\n".join(line.decode("utf-8", errors="replace") for line in lines)


_JINJA_EXPR = re.compile(r"\{\{.*?\}\}")
_JINJA_TAG = re.compile(r"\{%.*?%\}")


def _same_length(match: re.Match[str], fill: str) -> str:
    return fill * len(match.group().encode("utf-8"))  # bytes: ast column offsets are UTF-8 byte offsets


def _neutralise_jinja(text: str) -> str:
    """*text* with each ``{{ .. }}`` an identifier and each ``{% .. %}`` / ``{# .. #}`` blanks, same byte length.

    ``{# .. #}`` goes through the shared ``blank_jinja_comments`` (#17941). It blanks per character, so a non-ASCII
    character inside a Jinja comment shifts the byte columns after it on that line only.
    """
    text = _JINJA_EXPR.sub(lambda m: _same_length(m, "_"), blank_jinja_comments(text))
    return _JINJA_TAG.sub(lambda m: _same_length(m, " "), text)


def _parse(rel: str, text: str) -> ast.Module | None:
    """The tree of *text*; for ``.py.j2`` as-is first, then Jinja-neutralised. None when neither parses."""
    candidates = [text] if rel.endswith(".py") else [text, _neutralise_jinja(text)]
    for candidate in candidates:
        try:
            return parse_cache.parse(candidate)
        except (SyntaxError, ValueError):
            continue
    return None  # conservative: the mentions keep counting as callers


def blank_mentions(rel: str, text: str) -> str:
    """*text* with the prose and printed-only constants blanked; other suffixes and unparsable text unchanged."""
    if not rel.endswith((".py", ".py.j2")):
        return text
    tree = _parse(rel, text)
    if tree is None:
        return text
    parents = _parents(tree)
    nodes = _prose_pieces(tree, parents) + _printed_only_constants(tree, parents)
    return _blank(text, nodes) if nodes else text
