# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Find Chroma ``collection.get(...)`` calls that read without a bound (#23426).

A ``get`` with neither ``limit=`` nor ``ids=`` loads every matching row at once; on a large collection that
is gigabytes.  The one pager (``utils/chroma_paging.py``) is how production reads a collection, so a call
this detector reports is a read that bypasses it.

The receiver is RESOLVED to a Chroma collection, never matched by the word ``get``: ``dict.get`` and
``redis.get`` are positional and are not receivers of keyword-only reads.  A receiver is a collection when
it is

* the attribute ``_collection`` / ``chroma_collection`` (including ``vector_store._collection``);
* a name or ``self.<attr>`` assigned, in the same file, from a call to a collection factory
  (``get_collection`` / ``get_or_create_collection`` / ``create_collection`` / ``_get_collection`` /
  ``get_code_collection[_async]`` / ``_get_or_create_collection``), awaited or not, or from
  ``asyncio.to_thread`` of one;
* a function parameter whose name contains ``collection`` (a helper handed a collection) or that is
  annotated with a ``Collection`` type.

Only keyword-style calls count (``.get(where=...)``, ``.get(include=...)``, ``.get()``): Chroma reads are
keyword-only, and a positional argument is a ``dict``/Redis read.  Pure ``ast``; imports nothing from the repo.
"""

from __future__ import annotations

import ast

#: Callee names that return a Chroma collection.
FACTORIES = frozenset(
    {
        "get_collection",
        "get_or_create_collection",
        "create_collection",
        "_get_collection",
        "_get_or_create_collection",
        "get_code_collection",
        "get_code_collection_async",
    }
)
#: Attribute names that hold a Chroma collection wherever they appear.
COLLECTION_ATTRS = frozenset({"_collection", "chroma_collection"})
#: Keyword arguments that make a ``get`` bounded.
BOUNDS = frozenset({"limit", "ids"})


def _callee(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    return node.attr if isinstance(node, ast.Attribute) else None


def _unwrap(value: ast.AST) -> ast.AST:
    """The call under ``await`` / ``asyncio.to_thread(factory, ...)`` / a bare call."""
    if isinstance(value, ast.Await):
        value = value.value
    if isinstance(value, ast.Call) and _callee(value.func) == "to_thread" and value.args:
        return ast.Call(func=value.args[0], args=[], keywords=[])
    return value


def _is_factory_call(value: ast.AST | None) -> bool:
    call = _unwrap(value) if value is not None else None
    return isinstance(call, ast.Call) and _callee(call.func) in FACTORIES


def _target_key(target: ast.AST) -> str | None:
    """``name`` for a Name target, ``self.attr`` for an attribute on ``self``."""
    if isinstance(target, ast.Name):
        return target.id
    if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == "self":
        return f"self.{target.attr}"
    return None


def _assigned_collections(tree: ast.AST) -> set[str]:
    """Names / ``self.attr`` assigned from a collection factory anywhere in the file."""
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and _is_factory_call(node.value):
            found.update(k for t in node.targets if (k := _target_key(t)))
        elif isinstance(node, ast.AnnAssign) and _is_factory_call(node.value):
            if key := _target_key(node.target):
                found.add(key)
    return found


def _collection_params(tree: ast.AST) -> set[str]:
    """Parameter names that are collections: named ``*collection*`` or annotated with a Collection type."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for arg in [*node.args.args, *node.args.kwonlyargs, *node.args.posonlyargs]:
            note = ast.unparse(arg.annotation) if arg.annotation is not None else ""
            if "collection" in arg.arg.lower() or "Collection" in note:
                names.add(arg.arg)
    return names


def _receiver_key(recv: ast.AST) -> str | None:
    if isinstance(recv, ast.Attribute) and recv.attr in COLLECTION_ATTRS:
        return "<attr>"
    return _target_key(recv)


def _is_keyword_read(call: ast.Call) -> bool:
    return not call.args and (not call.keywords or any(k.arg is not None for k in call.keywords))


def _bounded(call: ast.Call) -> bool:
    return any(k.arg in BOUNDS for k in call.keywords)


def collection_gets(source: str) -> list[tuple[int, bool]]:
    """Every ``<chroma collection>.get(...)`` read in *source* as ``(line, bounded)``."""
    tree = ast.parse(source)
    known = _assigned_collections(tree) | _collection_params(tree)
    reads: list[tuple[int, bool]] = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get"):
            continue
        key = _receiver_key(node.func.value)
        if key is not None and (key == "<attr>" or key in known) and _is_keyword_read(node):
            reads.append((node.lineno, _bounded(node)))
    return sorted(reads)


def unbounded_gets(source: str) -> list[int]:
    """Lines of the collection ``get`` reads that carry neither ``limit=`` nor ``ids=``."""
    return [line for line, bounded in collection_gets(source) if not bounded]
