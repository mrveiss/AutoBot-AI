# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The knowledge base's own ChromaDB store, beside the default one (#23775).

The knowledge base writes its own collections at ``memory.chromadb.path``. Everything else, company
knowledge bases included, is written at the default store. A reader that shows both uses
:func:`with_own_store`:

* the own store contributes ONLY the knowledge base's collections (:func:`own_collection_names`), and for
  those it wins over a same-named copy in the default store;
* every other name comes from the default store alone. A copy in the configured directory (an operator who
  copied the whole store there) is never shown, so it cannot bring back a collection that was archived or
  deleted in the default store.

A read degrades: when the own store or its names cannot be read, the default store is still served and
the view says ``own_unavailable``. The delete checks (:func:`names_shadowed_in_default`) stay strict.
When the path is the default one, or a ChromaDB server is configured, there is one store and the default
client is returned unchanged. Nothing here creates a store or a collection, and nothing writes.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List

from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once
from config.manager import get_config_manager
from utils.async_chromadb_client import get_async_chromadb_client
from utils.chromadb_client import chromadb_endpoint

logger = get_logger(__name__)

#: What a response says when only the default store could be read. It names no path.
OWN_STORE_UNAVAILABLE = "The knowledge base's own store is unavailable; only the default store is shown."


class OwnStoreUnavailable(RuntimeError):
    """A name the default store does not hold, while the own store could not be read: absence is unknown."""


def own_store_path() -> str:
    """The path the running knowledge base opened; the setting only where this process has no instance.

    The instance keeps the path it started with, while the setting can change without a restart. Asking
    for it never creates or initialises one. The fallback reads the setting as
    ``KnowledgeBaseCore._init_chromadb_config`` does.
    """
    from knowledge_factory import peek_knowledge_base

    path = getattr(peek_knowledge_base(), "chromadb_path", None)
    if isinstance(path, str):
        return path
    return str(get_config_manager().get("memory.chromadb.path", "data/chromadb"))


def is_separate_store(path: str) -> bool:
    """True when *path* holds a local store that is not the default one."""
    default = chromadb_endpoint("")
    if chromadb_endpoint(path) == default:
        return False  # the same spelling, or a ChromaDB server, which ignores the path
    own = Path(path)
    # A directory with no store is not opened: opening it would create one.
    return own.resolve() != Path(default).resolve() and (own / "chroma.sqlite3").is_file()


def configured_collection_name() -> str:
    """The configured collection, read as ``KnowledgeBaseCore._init_chromadb_config`` reads it."""
    return str(get_config_manager().get("memory.chromadb.collection_name", "autobot_memory"))


def own_collection_names() -> set[str]:
    """The collections the knowledge base writes: the configured one and the active embedding space's."""
    from services.kb_wipe_chroma import kb_collection_names

    return set(kb_collection_names())


class BothStores:
    """The read side of a Chroma client: the default store, with the knowledge base's collections laid over it."""

    def __init__(self, default: Any, held: Dict[str, Any], own_unavailable: bool = False) -> None:
        self._default, self._held, self.own_unavailable = default, held, own_unavailable

    async def list_collections(self) -> List[str]:
        """Every name of the default store and every collection held from the own store, once."""
        listed = await self._default.list_collections()
        return sorted({item if isinstance(item, str) else item.name for item in listed} | set(self._held))

    async def get_collection(self, name: str) -> Any:
        """The own store's collection when it holds *name*, else the default store's."""
        if name in self._held:
            return self._held[name]
        if not self.own_unavailable:
            return await self._default.get_collection(name)
        collection = await self._default.get_collection_or_none(name)
        if collection is None:
            raise OwnStoreUnavailable("the knowledge base's own store is unavailable")
        return collection


async def _held_collections(path: str, names: Iterable[str] | None, wrap: Callable[[Any], Any] | None) -> dict:
    """``{name: collection}`` for each of the knowledge base's names that the own store holds."""
    if names is None:
        names = await asyncio.to_thread(own_collection_names)
    own = await get_async_chromadb_client(db_path=path)
    client = wrap(own) if wrap else own
    found = {name: await client.get_collection_or_none(name) for name in names}
    return {name: collection for name, collection in found.items() if collection is not None}


async def with_own_store(
    default: Any, path: str, names: Iterable[str] | None = None, wrap: Callable[[Any], Any] | None = None
) -> Any:
    """*default*, or a view over it and the knowledge base's collections in the separate store at *path*.

    *names* are the knowledge base's collections (default: :func:`own_collection_names`); *wrap* adapts the
    own store's client to the interface *default* has.
    """
    try:
        if not is_separate_store(path):
            return default
        return BothStores(default, await _held_collections(path, names, wrap))
    except Exception as exc:  # a read degrades to the default store and says so
        log_once(logger, logging.WARNING, "own-store", "Knowledge base store unavailable (%s)", type(exc).__name__)
        return BothStores(default, {}, own_unavailable=True)


async def names_shadowed_in_default(path: str) -> set[str]:
    """Names a view serves from the own store, so a default-store copy of them is not what is shown."""
    if not is_separate_store(path):
        return set()
    own = await get_async_chromadb_client(db_path=path)
    names = await asyncio.to_thread(own_collection_names)
    return {name for name in names if await own.get_collection_or_none(name) is not None}
