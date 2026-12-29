# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What counts as a durable write, and which modules the table declares as writers (#15669, #17450).

Shared by ``store_authority_test`` and the persisted-concepts guard. It is a module of its own because an image
leaves test files out, so a helper module may not import one (#14127).
"""

from __future__ import annotations

import ast
from pathlib import Path

from autobot_shared.store_authority import STORE_AUTHORITY, Store
from autobot_shared.testfile_names import is_test_filename

#: The registry module, skipped by the sweep. The entries live in ``store_authority_durable.py`` and
#: ``store_authority_volatile.py`` beside it, which write nothing.
_CANONICAL = Path("autobot_shared/store_authority.py")

# Methods that put bytes somewhere outliving the process, per store. Paired with
# a receiver test because the names are generic: `add` is ChromaDB's writer, a
# SQLAlchemy session's writer, and half the sets in the standard library.
_WRITES: dict[Store, tuple[frozenset[str], tuple[str, ...]]] = {
    Store.REDIS: (
        frozenset({"hset", "hmset", "set", "setex", "sadd", "rpush", "lpush", "zadd", "xadd", "json_set"}),
        ("redis", "pipe"),
    ),
    Store.CHROMADB: (
        frozenset({"add", "upsert", "add_documents", "insert_nodes"}),
        ("vector_store", "collection", "chroma"),
    ),
    Store.POSTGRES: (frozenset({"add", "add_all", "merge", "bulk_save_objects"}), ("session",)),
    Store.DISK: (frozenset({"write_text", "write_bytes"}), ("path", "file")),
}


def _receiver(node: ast.expr) -> str:
    """Lower-cased dotted text of the object an attribute hangs off."""
    parts: list[str] = []
    cursor = node
    while isinstance(cursor, ast.Attribute):
        parts.append(cursor.attr)
        cursor = cursor.value
    if isinstance(cursor, ast.Name):
        parts.append(cursor.id)
    elif isinstance(cursor, ast.Call):
        parts.append(_receiver(cursor.func) or "call")
    return ".".join(reversed(parts)).lower()


def _is_test(relative: str) -> bool:
    """A test module, by this repo's conventions -- not by "test" appearing anywhere.

    A substring check over the filename exempts production modules that merely
    contain the word: ``env_registry_testing.py``, ``testing_pattern_analyzer.py``
    and fifteen others in this tree. Any of them could write two durable stores
    and never appear in :func:`dual_store_modules`, which is the regression this
    file exists to catch.
    """
    path = Path(relative)
    return is_test_filename(path.name, include_js=False) or "tests" in path.parts or path.parts[0] == "repo_tests"


def _declared_write_sites() -> set[str]:
    return {site for concept in STORE_AUTHORITY.values() for site in concept.write_sites}
