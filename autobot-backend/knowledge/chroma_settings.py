# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Where the knowledge base keeps its vectors: the ``memory.chromadb`` settings (#23767).

The knowledge base and the approved wipe both read them here, so a wipe always acts on the store
the knowledge base uses. Until #23767 these settings were ignored and every installation used the
defaults, so a configured path may point away from a store that holds the vectors.
:func:`refuse_if_default_store_holds_data` stops there, rather than showing an empty knowledge base.

Only the knowledge base's own collections follow ``memory.chromadb.path``. Company knowledge bases
and the document index are opened at the default store by their own code.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Iterable

DEFAULT_PATH = "data/chromadb"
DEFAULT_COLLECTION = "autobot_memory"


class DefaultStoreHoldsData(RuntimeError):
    """A new store path is configured while the default store still holds the knowledge base's vectors."""


def configured_path(manager: Any) -> str:
    """The configured store path; blank or unset means the default."""
    return str(manager.get_nested("memory.chromadb.path", DEFAULT_PATH) or DEFAULT_PATH)


def configured_collection(manager: Any) -> str:
    """The configured collection name; blank or unset means the default."""
    return str(manager.get_nested("memory.chromadb.collection_name", DEFAULT_COLLECTION) or DEFAULT_COLLECTION)


def hnsw_settings(manager: Any) -> tuple[str, int, int, int]:
    """``(space, construction_ef, search_ef, M)`` for a new collection; the defaults suit 545K+ vectors (#72)."""

    def read(name: str, default: Any) -> Any:
        return manager.get_nested(f"memory.chromadb.hnsw.{name}", default) or default

    construction_ef, search_ef, m = read("construction_ef", 300), read("search_ef", 100), read("M", 32)
    return str(read("space", "cosine")), int(construction_ef), int(search_ef), int(m)


def _is_another_store(path: str) -> bool:
    """Whether *path* opens a store other than an existing default one. Never creates either."""
    from utils.chromadb_client import chromadb_endpoint

    if chromadb_endpoint(path) == chromadb_endpoint(DEFAULT_PATH):
        return False  # the same path, or a ChromaDB server, which ignores the path
    default = Path(DEFAULT_PATH)
    return Path(path).resolve() != default.resolve() and (default / "chroma.sqlite3").is_file()


async def refuse_if_default_store_holds_data(path: str, collections: Iterable[str]) -> None:
    """Raise when *path* is not the default store and that one still holds the knowledge base's vectors.

    Read only. *collections* are the names the knowledge base uses now; the default name is always checked
    too. A default store that cannot be read raises as well: unknown is not empty.
    """
    if not await asyncio.to_thread(_is_another_store, path):
        return
    from knowledge.backends import get_async_default_client

    client = await get_async_default_client(db_path=DEFAULT_PATH)
    held = []
    for name in dict.fromkeys([DEFAULT_COLLECTION, *collections]):
        collection = await client.get_collection_or_none(name)
        if collection is not None and (count := int(await collection.count())):
            held.append(f"{name} ({count} vectors)")
    if held:
        raise DefaultStoreHoldsData(
            f"memory.chromadb.path is {path!r}, but the default store {DEFAULT_PATH!r} still holds "
            f"{', '.join(held)}. The knowledge base will not start on the new path, because it would look "
            "empty. Set the path back to the default, or move these collections first. Nothing was changed."
        )
