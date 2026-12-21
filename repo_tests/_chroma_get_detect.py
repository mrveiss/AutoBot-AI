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
* a name, ``self.<attr>`` or dotted chain assigned, in the same file, from a call to a collection factory
  (``get_collection`` / ``get_or_create_collection`` / ``create_collection`` / ``_get_collection`` /
  ``get_code_collection[_async]`` / ``_get_or_create_collection``), awaited or not, or from
  ``asyncio.to_thread`` of one; an alias of a known receiver (``c = x._collection``, ``c2 = c``) and a loop
  variable over known receivers (``for c in [a, b]``) are known too; so is ``self.a.coll`` when this file
  assigns ``self.coll`` from a factory (a receiver not rooted at ``self`` is never guessed at);
* a function parameter whose name contains ``collection`` (a helper handed a collection) or that is
  annotated with a ``Collection`` type.

Only keyword-style calls count (``.get(where=...)``, ``.get(include=...)``, ``.get()``, ``.get(**kw)``):
Chroma reads are keyword-only, and a positional argument is a ``dict``/Redis read.  A read is bounded only by
a ``limit=`` that is not the constant ``None`` or by ``ids=``; ``**kwargs`` alone proves nothing.
Pure ``ast``; imports nothing from the repo.
"""

from __future__ import annotations

import ast

from tools.lint import _parse_cache as parse_cache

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
    """``name`` for a Name, a dotted ``self.a.b`` chain for attributes rooted at a Name."""
    if isinstance(target, ast.Name):
        return target.id
    if isinstance(target, ast.Attribute):
        base = _target_key(target.value)
        return f"{base}.{target.attr}" if base else None
    return None


def _is_known_receiver(node: ast.AST, known: set[str]) -> bool:
    """A collection: the ``_collection`` attribute, or a name / dotted chain already known to hold one.

    A chain is known when it is assigned from a factory or aliases a known receiver (``self.store.coll``);
    a chain that merely ENDS in a known leaf name is not enough, so ``other.col`` is not guessed at.
    """
    if isinstance(node, ast.Attribute) and node.attr in COLLECTION_ATTRS:
        return True
    key = _target_key(node)
    if key is None:
        return False
    if key in known:
        return True
    # ``self.store.coll``: rooted at ``self``, and this file assigns ``self.coll`` from a factory.  An unrelated
    # root (``other.coll``) is not guessed at.
    return isinstance(node, ast.Attribute) and key.startswith("self.") and f"self.{node.attr}" in known


def _binding_pairs(tree: ast.AST):
    """Every ``(target, value)`` assignment, plus ``for c in <iterable>`` as ``(c, iterable)``."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            yield from ((t, node.value) for t in node.targets)
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            yield node.target, node.value
        elif isinstance(node, (ast.For, ast.AsyncFor)):
            yield node.target, node.iter


def _is_collection_source(value: ast.AST, known: set[str]) -> bool:
    """A factory call, or a known receiver (alias), or an iterable of them (``for c in [a, b]``)."""
    if _is_factory_call(value) or _is_known_receiver(value, known):
        return True
    if isinstance(value, (ast.List, ast.Tuple, ast.Set)):
        return any(_is_collection_source(e, known) for e in value.elts)
    return False


def _assigned_collections(tree: ast.AST, seed: set[str]) -> set[str]:
    """Names / dotted chains that hold a collection, to a fixed point over alias assignments and ``for`` loops."""
    known: set[str] = set(seed)
    pairs = list(_binding_pairs(tree))
    changed = True
    while changed:
        changed = False
        for target, value in pairs:
            key = _target_key(target)
            if key and key not in known and _is_collection_source(value, known):
                known.add(key)
                changed = True
    return known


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


def _is_keyword_read(call: ast.Call) -> bool:
    """Chroma reads are keyword-only (``.get(where=..)``, ``.get(**kw)``, ``.get()``); a positional is a dict read."""
    return not call.args


def _is_none(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value is None


def _bounded(call: ast.Call) -> bool:
    """Bounded by a ``limit=`` that is not the constant ``None``, or by ``ids=``; ``**kwargs`` alone proves nothing."""
    return any(k.arg in BOUNDS and not _is_none(k.value) for k in call.keywords)


def collection_gets(source: str) -> list[tuple[int, bool]]:
    """Every ``<chroma collection>.get(...)`` read in *source* as ``(line, bounded)``."""
    tree = parse_cache.parse(source)
    known = _assigned_collections(tree, _collection_params(tree))
    reads: list[tuple[int, bool]] = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get"):
            continue
        if _is_known_receiver(node.func.value, known) and _is_keyword_read(node):
            reads.append((node.lineno, _bounded(node)))
    return sorted(reads)


def unbounded_gets(source: str) -> list[int]:
    """Lines of the collection ``get`` reads that carry neither ``limit=`` nor ``ids=``."""
    return [line for line, bounded in collection_gets(source) if not bounded]
