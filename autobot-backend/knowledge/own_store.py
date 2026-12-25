# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The knowledge base's own ChromaDB store, beside the default one (#23775).

The knowledge base writes its own collections at ``memory.chromadb.path``. Everything else, company
knowledge bases included, is written at the default store. A reader that shows both uses
:func:`with_own_store`, which serves each name from the store its writers use:

* the knowledge base's collections (:func:`own_collection_names`) come from its own store, so a
  same-named copy left in the default store never hides the live one;
* every other name comes from the default store, so a copy of it in the configured directory (an
  operator who copied the whole store there) never hides the live one.

A name that only one store holds is served from that store. When the path is the default one, or a
ChromaDB server is configured, there is one store and the default client is returned unchanged.
Nothing here creates a store or a collection, and nothing writes.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Callable, Iterable, List

from config.manager import get_config_manager
from utils.async_chromadb_client import get_async_chromadb_client
from utils.chromadb_client import chromadb_endpoint


def own_store_path() -> str:
    """The knowledge base's store path, read as ``KnowledgeBaseCore._init_chromadb_config`` reads it."""
    return str(get_config_manager().get("memory.chromadb.path", "data/chromadb"))


def is_separate_store(path: str) -> bool:
    """True when *path* holds a local store that is not the default one."""
    default = chromadb_endpoint("")
    if chromadb_endpoint(path) == default:
        return False  # the same spelling, or a ChromaDB server, which ignores the path
    own = Path(path)
    # A directory with no store is not opened: opening it would create one.
    return own.resolve() != Path(default).resolve() and (own / "chroma.sqlite3").is_file()


def own_collection_names() -> set[str]:
    """The collections the knowledge base writes: the configured one and the active embedding space's."""
    from services.kb_wipe_chroma import kb_collection_names

    return set(kb_collection_names())


class BothStores:
    """The read side of a Chroma client over the knowledge base's own store and the default one."""

    def __init__(self, default: Any, own: Any, own_names: Iterable[str]) -> None:
        self._default, self._own, self._own_names = default, own, frozenset(own_names)

    async def list_collections(self) -> List[str]:
        """Every name of either store, once."""
        listed = [*await self._default.list_collections(), *await self._own.list_collections()]
        return sorted({item if isinstance(item, str) else item.name for item in listed})

    async def get_collection(self, name: str) -> Any:
        """The collection from the store that wins for *name*; raises as the client does when neither has it."""
        first, second = (self._own, self._default) if name in self._own_names else (self._default, self._own)
        collection = await first.get_collection_or_none(name)
        return collection if collection is not None else await second.get_collection(name)


async def with_own_store(default: Any, path: str, wrap: Callable[[Any], Any] | None = None) -> Any:
    """*default*, or a view over it and the store at *path* when that is a separate one.

    *wrap* adapts the own store's client to the interface *default* has.
    """
    if not is_separate_store(path):
        return default
    own = await get_async_chromadb_client(db_path=path)
    names = await asyncio.to_thread(own_collection_names)
    return BothStores(default, wrap(own) if wrap else own, names)


async def names_shadowed_in_default(path: str) -> set[str]:
    """Names a view serves from the own store, so a default-store copy of them is not what is shown."""
    if not is_separate_store(path):
        return set()
    own = await get_async_chromadb_client(db_path=path)
    names = await asyncio.to_thread(own_collection_names)
    return {name for name in names if await own.get_collection_or_none(name) is not None}
