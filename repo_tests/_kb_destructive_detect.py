# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The detectors behind ``kb_destructive_paths_guard_21383_test.py`` (#21383, #17038).

Three ways a source file deletes knowledge-base data, each reported as one kind (``kinds_in``), and the
functions that delete a fact or vector rows, reported by name (``fact_delete_sites``):

* ``index-or-flush``: the text names ``FT.DROPINDEX``, ``dropindex``, ``flushdb`` or ``flushall`` (a regex, so it
  reads ``.sh`` files too);
* ``collection-delete``: Python that names ``delete_collection`` or ``bulk_delete_collection_facts`` as an
  attribute, called or handed on (``asyncio.to_thread(client.delete_collection, ...)``); a definition is not a use;
* ``key-delete``: Python that opens the knowledge database (``"knowledge"`` as the database argument or
  ``RedisDatabase.KNOWLEDGE``) and also unlinks keys or deletes them in bulk (``delete(*keys)``).

A fact-delete site is a function that names one of the knowledge base's delete methods (``delete_fact``,
``bulk_delete``, ...), deletes through a knowledge-base handle (``kb.redis_client.delete``), deletes a key named
``fact:...`` or ``fact_key``, or deletes vector rows (``delete(ids=...)`` / ``delete(where=...)``). Each is
reported whether it is called or handed on (``asyncio.to_thread(kb.redis_client.delete, key)``).
"""

from __future__ import annotations

import ast
import re

from tools.lint._parse_cache import parse

INDEX_OR_FLUSH = "index-or-flush"
COLLECTION_DELETE = "collection-delete"
KEY_DELETE = "key-delete"

_INDEX_OR_FLUSH_RE = re.compile(r"dropindex|flushdb|flushall", re.IGNORECASE)
_COLLECTION_VERBS = frozenset({"delete_collection", "bulk_delete_collection_facts"})
_DATABASE_KEYWORDS = frozenset({"database", "db", "redis_db"})


def _is_knowledge_name(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value == "knowledge"


def _names_database_constant(node: ast.AST) -> bool:
    """``DATABASE = "knowledge"`` or ``DATABASE: str = "knowledge"``: a constant a client factory is called with."""
    if isinstance(node, ast.Assign):
        targets = node.targets
    elif isinstance(node, ast.AnnAssign) and node.value is not None:
        targets = [node.target]
    else:
        return False
    if not _is_knowledge_name(node.value):
        return False
    return any(isinstance(t, ast.Name) and ("DATABASE" in t.id or t.id.endswith("_DB")) for t in targets)


def _opens_knowledge_db(node: ast.AST) -> bool:
    if isinstance(node, ast.Attribute) and node.attr == "KNOWLEDGE":
        return True
    if _names_database_constant(node):
        return True
    if isinstance(node, ast.keyword):
        return node.arg in _DATABASE_KEYWORDS and _is_knowledge_name(node.value)
    return isinstance(node, ast.Call) and bool(node.args) and _is_knowledge_name(node.args[0])


def _is_os_module(node: ast.AST) -> bool:
    return isinstance(node, ast.Name) and node.id in ("os", "_os")


def _deletes_keys(node: ast.AST) -> bool:
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
        return False
    if node.func.attr == "unlink":  # a Redis UNLINK names keys; ``Path.unlink()`` / ``os.unlink(p)`` is a file
        named_keys = bool(node.args) and not any(k.arg == "missing_ok" for k in node.keywords)
        return named_keys and not _is_os_module(node.func.value)
    return node.func.attr == "delete" and any(isinstance(a, ast.Starred) for a in node.args)


def _python_kinds(source: str, filename: str) -> set[str]:
    tree = parse(source, filename)
    nodes = list(ast.walk(tree))
    kinds = set()
    if any(isinstance(n, ast.Attribute) and n.attr in _COLLECTION_VERBS for n in nodes):
        kinds.add(COLLECTION_DELETE)
    if any(_opens_knowledge_db(n) for n in nodes) and any(_deletes_keys(n) for n in nodes):
        kinds.add(KEY_DELETE)
    return kinds


def kinds_in(source: str, filename: str) -> set[str]:
    """Which destructive kinds *source* contains; an unparseable ``.py`` yields only the text match."""
    kinds = {INDEX_OR_FLUSH} if _INDEX_OR_FLUSH_RE.search(source) else set()
    if filename.endswith(".py"):
        try:
            kinds |= _python_kinds(source, filename)
        except SyntaxError:
            pass
    return kinds


_FACT_VERBS = frozenset(
    {
        "delete_fact",
        "delete_fact_if_unchanged",
        "delete_fact_as_checked",
        "delete_fact_as_listed",
        "bulk_delete",
        "delete_selected_facts",
        "delete_facts_by_session",
        "_durable_delete",
    }
)
_DELETE_ATTRS = frozenset({"delete", "unlink"})
_KB_NAMES = frozenset({"kb", "_kb", "kb_instance", "knowledge_base", "_knowledge_base"})


def _is_delete_attr(node: ast.AST) -> bool:
    return isinstance(node, ast.Attribute) and node.attr in _DELETE_ATTRS


def _through_kb(node: ast.AST) -> bool:
    """Whether the receiver of ``a.b().delete`` passes through a knowledge-base handle."""
    while isinstance(node, (ast.Attribute, ast.Call, ast.Subscript)):
        if isinstance(node, ast.Attribute) and node.attr in _KB_NAMES:
            return True
        node = node.func if isinstance(node, ast.Call) else node.value
    return isinstance(node, ast.Name) and node.id in _KB_NAMES


def _names_fact_key(node: ast.AST) -> bool:
    for part in ast.walk(node):
        if isinstance(part, ast.Constant) and isinstance(part.value, str) and part.value.startswith("fact:"):
            return True
        name = getattr(part, "id", None) or getattr(part, "attr", None)
        if isinstance(name, str) and "fact_key" in name:
            return True
    return False


def _deletes_named_rows(node: ast.AST) -> bool:
    """A delete call (or hand-off) that names a fact key or vector rows."""
    if not isinstance(node, ast.Call):
        return False
    if not (_is_delete_attr(node.func) or any(_is_delete_attr(a) for a in node.args)):
        return False
    if any(k.arg in ("ids", "where") for k in node.keywords):
        return True
    return any(_names_fact_key(a) for a in node.args if not _is_delete_attr(a))


def _is_fact_delete(node: ast.AST) -> bool:
    if isinstance(node, ast.Attribute):
        return node.attr in _FACT_VERBS or (node.attr in _DELETE_ATTRS and _through_kb(node.value))
    return _deletes_named_rows(node)


def fact_delete_sites(source: str, filename: str) -> set[str]:
    """The dotted names of the functions in a ``.py`` source that delete a fact or vector rows."""
    if not filename.endswith(".py"):
        return set()
    try:
        tree = parse(source, filename)
    except SyntaxError:
        return set()
    found: set[str] = set()
    pending = [(tree, ())]
    while pending:
        node, scope = pending.pop()
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            scope = (*scope, node.name)
        if _is_fact_delete(node):
            found.add(".".join(scope) or "<module>")
        pending.extend((child, scope) for child in ast.iter_child_nodes(node))
    return found
