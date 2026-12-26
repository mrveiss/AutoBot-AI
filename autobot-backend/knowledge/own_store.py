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
from typing import Any, Callable, Dict, Iterable, List

from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once
from config.manager import get_config_manager
from knowledge.chroma_settings import configured_path, holds_store, is_default_store
from utils.async_chromadb_client import get_async_chromadb_client

logger = get_logger(__name__)

#: What a response says when only the default store could be read. It names no path.
OWN_STORE_UNAVAILABLE = "The knowledge base's own store is unavailable; only the default store is shown."


class OwnStoreUnavailable(RuntimeError):
    """A name the default store does not hold, while the own store could not be read: absence is unknown."""


def own_store_path() -> str:
    """The path the running knowledge base opened; the setting only where this process has no instance.

    The instance keeps the path it started with, while the setting can change without a restart. Asking
    for it never creates or initialises one.
    """
    from knowledge_factory import peek_knowledge_base

    path = getattr(peek_knowledge_base(), "chromadb_path", None)
    if isinstance(path, str):
        return path
    return configured_path(get_config_manager())


def is_separate_store(path: str) -> bool:
    """True when *path* holds a local store that is not the default one."""
    # A directory with no store is not opened: opening it would create one.
    return not is_default_store(path) and holds_store(path)


def own_collection_names() -> set[str]:
    """The knowledge base's collections: the configured one, the active embedding space's, and the bound one.

    The bound one is what the running knowledge base uses; a setting changed since it started can name another.
    """
    from knowledge_factory import peek_knowledge_base
    from services.kb_wipe_chroma import kb_collection_names

    names = set(kb_collection_names())
    bound = getattr(peek_knowledge_base(), "chromadb_collection", None)
    if isinstance(bound, str):
        names.add(bound)
    return names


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


async def explorer_view(default: Any) -> Any:
    """:func:`with_own_store` for a reader that has no knowledge base handed to it.

    A separate store is shown only while a knowledge base runs on it. After a refused or failed start, or
    before startup has finished, the live vectors can still be in the default store and the configured
    directory can hold a copy, so only the default store is served and the view says so.
    """
    from knowledge_factory import peek_knowledge_base

    path = own_store_path()
    try:
        unused = peek_knowledge_base() is None and is_separate_store(path)
    except OSError:  # a path that cannot be examined is not shown either
        unused = True
    if unused:
        return BothStores(default, {}, own_unavailable=True)
    return await with_own_store(default, path)


async def names_shadowed_in_default(path: str) -> set[str]:
    """Names a view serves from the own store, so a default-store copy of them is not what is shown."""
    if not is_separate_store(path):
        return set()
    own = await get_async_chromadb_client(db_path=path)
    names = await asyncio.to_thread(own_collection_names)
    return {name for name in names if await own.get_collection_or_none(name) is not None}
