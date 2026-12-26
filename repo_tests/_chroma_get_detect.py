# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Find Chroma ``collection.get(...)`` calls that read without a bound (#23426).

A ``get`` with neither ``limit=`` nor ``ids=`` loads every matching row at once; on a large collection that
is gigabytes.  The one pager (``utils/chroma_paging.py``) is how production reads a collection, so a call
this detector reports is a read that bypasses it.

The receiver is RESOLVED to a Chroma collection, never matched by the word ``get``: ``dict.get`` and
``redis.get`` are not collections, so their ``get`` is never a read here.  A receiver is a collection when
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

A read is the call itself (``col.get(where=w)``) or a ``get`` handed to an execution wrapper with its arguments
(``asyncio.to_thread(col.get, where=w)``, ``loop.run_in_executor(None, col.get, ...)``, ``partial(col.get, ...)``);
a paging helper that is handed ``col.get`` without arguments (``gather_pages(col.get, ...)``) supplies ``limit``
and ``offset`` itself and is not a read here.

On a resolved collection the first POSITIONAL argument is ``ids`` (``AsyncChromaCollection.get(ids=None, ...)``),
so ``col.get(None, where=w)`` and ``col.get(*args)`` are reads that carry no bound, while ``col.get(ids_list)`` is
a bounded point lookup and is not listed.  A read is bounded only by a ``limit=`` or ``ids=`` that is not the
constant ``None``; ``**kwargs`` alone proves nothing.
A bound that is a local name every assignment of which, in the enclosing function, is ``None`` (``n = None``;
``col.get(where=w, limit=n)``; ``n: int = None`` counts as ``n = None``) is the constant ``None`` too; a name with
any other binding is trusted as a bound.  Not tracked: aliases of the method (``g = col.get``), other wrappers
(``executor.submit(col.get, ...)``) and a ``None`` bound in an enclosing scope (a name is resolved in the call's own
function only).
Pure ``ast``; imports nothing from the repo.
"""

from __future__ import annotations

import ast

from autobot_shared.ast_own_scope import scope_nodes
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


#: Execution wrappers -> index of the argument they call; the arguments after it are forwarded to it.
WRAPPERS = {"to_thread": 0, "partial": 0, "run_in_executor": 1}


def _is_none(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value is None


def _other_bindings(scope: ast.AST, nodes: list[ast.AST], none_targets: set[ast.AST]) -> set[str]:
    """Names *scope* binds in any way other than ``name = None``: parameters, loops, imports, ``global`` ..."""
    bound = {a.arg for a in ast.walk(scope.args) if isinstance(a, ast.arg)} if hasattr(scope, "args") else set()
    for node in nodes:
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)) and node not in none_targets:
            bound.add(node.id)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            bound.update(node.names)
        elif isinstance(node, ast.alias):
            bound.add((node.asname or node.name).split(".")[0])
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.ExceptHandler)):
            bound.add(node.name)
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
            bound.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            bound.add(node.rest)
    return bound


def _none_names(scope: ast.AST) -> set[str]:
    """Local names of *scope* that are definitely ``None``: assigned ``None`` and bound nowhere else."""
    nodes = list(scope_nodes(scope))
    assigns = [n for n in nodes if isinstance(n, (ast.Assign, ast.AnnAssign)) and n.value and _is_none(n.value)]
    targets = [t for n in assigns for t in (n.targets if isinstance(n, ast.Assign) else [n.target])]
    none_targets = {t for t in targets if isinstance(t, ast.Name)}
    return {t.id for t in none_targets} - _other_bindings(scope, nodes, none_targets)


def _is_absent(node: ast.AST, none_names: set[str]) -> bool:
    """The constant ``None``, or a local name that is definitely ``None``."""
    return _is_none(node) or (isinstance(node, ast.Name) and node.id in none_names)


def _bounded(keywords: list[ast.keyword], none_names: set[str]) -> bool:
    """Bounded by a ``limit=`` / ``ids=`` that is present; ``**kwargs`` alone proves nothing."""
    return any(k.arg in BOUNDS and not _is_absent(k.value, none_names) for k in keywords)


def _is_collection_read(args: list[ast.expr], none_names: set[str]) -> bool:
    """False for a ``get`` whose first POSITIONAL argument is ``ids`` and is present: a point lookup, bounded."""
    return not args or isinstance(args[0], ast.Starred) or _is_absent(args[0], none_names)


def _read_parts(call: ast.Call):
    """``(receiver, forwarded positional args, keywords)`` when *call* is a ``.get`` read or runs one, else None."""
    func = call.func
    if isinstance(func, ast.Attribute) and func.attr == "get":
        return func.value, call.args, call.keywords
    at = WRAPPERS.get(_callee(func) or "")
    if at is not None and len(call.args) > at:
        target = call.args[at]
        if isinstance(target, ast.Attribute) and target.attr == "get":
            return target.value, call.args[at + 1 :], call.keywords
    return None


def _scopes(scope: ast.AST, outer: frozenset[str] = frozenset()):
    """``(scope, definitely-None names)`` for *scope* and each def and class under it.

    A class body also sees the ``None`` names of the nearest function or module around it, unless it binds them.
    """
    none_names = _none_names(scope)
    if isinstance(scope, ast.ClassDef):
        none_names |= outer - _other_bindings(scope, list(scope_nodes(scope)), set())
    yield scope, none_names
    passed = outer if isinstance(scope, ast.ClassDef) else frozenset(none_names)
    for node in scope_nodes(scope, enter=(ast.Lambda,)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield from _scopes(node, passed)


def collection_gets(source: str) -> list[tuple[int, bool]]:
    """Every ``<chroma collection>.get(...)`` read in *source* as ``(line, bounded)``."""
    tree = parse_cache.parse(source)
    known = _assigned_collections(tree, _collection_params(tree))
    reads: list[tuple[int, bool]] = []
    for scope, none_names in _scopes(tree):
        # A read in a lambda is judged with the names of the scope around it; only that scope binds them.
        for node in scope_nodes(scope, enter=(ast.Lambda,)):
            parts = _read_parts(node) if isinstance(node, ast.Call) else None
            if parts and _is_known_receiver(parts[0], known) and _is_collection_read(parts[1], none_names):
                reads.append((node.lineno, _bounded(parts[2], none_names)))
    return sorted(reads)


def unbounded_gets(source: str) -> list[int]:
    """Lines of the collection ``get`` reads that carry neither ``limit=`` nor ``ids=``."""
    return [line for line, bounded in collection_gets(source) if not bounded]
