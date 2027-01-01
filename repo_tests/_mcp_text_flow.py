# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Whether an MCP path can hand on a server's text that the content firewall has not judged (#23752).

Used by ``mcp_server_text_screened_23752_test.py``. Within one function, in line order, a name assigned from a call
that reads from a server (:data:`SOURCES`) is unchecked, and so is what is built from it, what a loop takes from it,
and what is added to it, until it is assigned from one of :data:`SCREENS`. The name of an exception caught around
such a read is unchecked too, since its text may quote the server. A function fails when it returns, yields, raises
or logs something unchecked. Importing a screen, or calling one and dropping what it gives back, clears nothing.

It does not see:

* a value kept on an object, put in a container or queue (``append``, item assignment, ``put``) and read elsewhere,
  so the tool listings of the client and of a skill and the SSE reader's queue are not judged by it;
* a source under a name not listed here, a helper that reads and returns for another function, or a name bound by
  ``with ... as``, ``:=`` or ``match``;
* text passed into another call is not followed into it: only what that call gives back stays unchecked;
* a check that runs only on one branch of an ``if`` whose other branch falls through to the same return.
"""

from __future__ import annotations

import ast
from typing import Iterator

from tools.lint._parse_cache import parse

#: Methods whose result is what a server sent.
SOURCES = frozenset(
    {"json", "text", "read", "readline", "receive", "call_tool"}
    | {"_call", "_call_inprocess", "_exchange", "_reply", "_drain_and_read", "_recv"}
)
#: What judges it: the MCP client's shared check, and the ones that hand on only what it passes.
SCREENS = frozenset({"_screened", "screened_value", "screened_outcome", "_checked_answer", "_passing_entries"})
#: Calls whose result says nothing of what they were given: for the bridge ones a status, field names or a kind.
_OPAQUE = frozenset({"len", "isinstance", "type", "bool"})
_KIND_ONLY = frozenset({"bridge_refusal", "bridge_call_failure", "describe_failure"})
_LOGGERS = frozenset({"debug", "info", "warning", "error", "exception", "critical"})


def _name(node: ast.AST) -> str:
    return node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else ""


def _checked_receivers(function: ast.AST) -> set[str]:
    """Names bound by ``with MCPClient(...) as x``: that client judges what it returns."""
    items = (i for n in ast.walk(function) if isinstance(n, (ast.With, ast.AsyncWith)) for i in n.items)
    return {
        _name(i.optional_vars)
        for i in items
        if isinstance(i.context_expr, ast.Call) and _name(i.context_expr.func) == "MCPClient" and i.optional_vars
    }


def _is_source(call: ast.Call, checked: set[str]) -> bool:
    if _name(call.func) not in SOURCES:
        return False
    if not isinstance(call.func, ast.Attribute):
        return False
    receiver = call.func.value
    if _name(receiver) in checked or _name(receiver) == "json":  # ``json.dumps``-like module calls
        return False
    return not (isinstance(receiver, ast.Call) and _name(receiver.func) == "get_mcp_external_bridge")


def _unchecked(node: ast.AST, held: set[str], checked: set[str]) -> bool:
    if isinstance(node, ast.Call):
        if _name(node.func) in SCREENS | _OPAQUE | _KIND_ONLY:
            return False
        if _is_source(node, checked):
            return True
    if isinstance(node, ast.Name):
        return node.id in held
    return any(_unchecked(child, held, checked) for child in ast.iter_child_nodes(node))


def _targets(node: ast.stmt) -> list[str]:
    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    return [n.id for target in targets for n in ast.walk(target) if isinstance(n, ast.Name)]


def _leaks(node: ast.AST, held: set[str], checked: set[str]) -> bool:
    if isinstance(node, (ast.Return, ast.Yield, ast.Raise)):
        return any(_unchecked(child, held, checked) for child in ast.iter_child_nodes(node))
    if isinstance(node, ast.Call) and _name(node.func) in _LOGGERS:
        return any(_unchecked(arg, held, checked) for arg in node.args)
    return False


def _handlers_of_reads(function: ast.AST, checked: set[str]) -> set[ast.ExceptHandler]:
    """The ``except`` clauses around a read from a server."""
    tries = (n for n in ast.walk(function) if isinstance(n, ast.Try))
    return {
        handler
        for node in tries
        if any(isinstance(n, ast.Call) and _is_source(n, checked) for part in node.body for n in ast.walk(part))
        for handler in node.handlers
    }


def _mark(node: ast.AST, held: set[str], checked: set[str]) -> None:
    """Update the unchecked names for one assignment or loop."""
    if isinstance(node, (ast.For, ast.AsyncFor)):
        value, names = node.iter, [n.id for n in ast.walk(node.target) if isinstance(n, ast.Name)]
    else:
        value, names = node.value, _targets(node)
    dirty = _unchecked(value, held, checked)
    if not isinstance(node, ast.AugAssign):  # adding to a name keeps what it already holds
        held.difference_update(names)
    held.update(names if dirty else [])


def scan_function(function: ast.AST) -> list[int]:
    """The lines at which *function* returns, yields, raises or logs something unchecked."""
    checked, held, found = _checked_receivers(function), set(), []
    caught = _handlers_of_reads(function, checked)
    for node in sorted(ast.walk(function), key=lambda n: (getattr(n, "lineno", 0), getattr(n, "col_offset", 0))):
        assigns = isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)) and node.value is not None
        if assigns or isinstance(node, (ast.For, ast.AsyncFor)):
            _mark(node, held, checked)
        elif node in caught and node.name:
            held.add(node.name)
        elif _leaks(node, held, checked):
            found.append(node.lineno)
    return found


def _functions(node: ast.AST, prefix: str = "") -> Iterator[tuple[str, ast.AST]]:
    """``(qualified name, function)`` for every function under *node*: ``Class.method``, ``outer.inner``."""
    for child in ast.iter_child_nodes(node):
        named = isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        name = f"{prefix}{child.name}" if named else ""
        if named and not isinstance(child, ast.ClassDef):
            yield name, child
        yield from _functions(child, f"{name}." if named else prefix)


def scan(source: str) -> dict[str, list[int]]:
    """``{qualified name: lines}`` for each function of *source* that lets unchecked server text out."""
    return {name: lines for name, function in _functions(parse(source)) if (lines := scan_function(function))}
