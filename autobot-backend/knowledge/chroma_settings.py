# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Where the knowledge base keeps its vectors: the ``memory.chromadb`` settings (#23767).

The knowledge base and the approved wipe both read them here, so a wipe always acts on the store
the knowledge base uses. Until #23767 these settings were ignored and every installation used the
defaults, so a configured path or name may point away from the vectors.
:func:`refuse_if_vectors_would_be_hidden` stops there, rather than showing an empty knowledge base.

Only the knowledge base's own collections follow ``memory.chromadb.path``. Company knowledge bases
and the document index are opened at the default store by their own code.
"""

from __future__ import annotations

import asyncio
from typing import Any, Iterable

from autobot_shared.logging_manager import get_logger
from autobot_shared.runtime_data_paths import DEFAULT_CHROMADB_SPELLING, chromadb_store_dir

logger = get_logger(__name__)

DEFAULT_PATH = DEFAULT_CHROMADB_SPELLING  # "no override": chromadb_store_dir says which folder (#18336)
DEFAULT_COLLECTION = "autobot_memory"


class VectorsWouldBeHidden(RuntimeError):
    """The configured path or collection name would leave the knowledge base's vectors behind."""


def configured_path(manager: Any) -> str:
    """The configured store path; blank or unset means the default."""
    return str(manager.get_nested("memory.chromadb.path", DEFAULT_PATH) or DEFAULT_PATH)


def configured_collection(manager: Any) -> str:
    """The configured collection name; blank or unset means the default."""
    return str(manager.get_nested("memory.chromadb.collection_name", DEFAULT_COLLECTION) or DEFAULT_COLLECTION)


#: ``(manager, path, collection)`` the knowledge base of this process started with; None before it starts.
_started_with: tuple[Any, str, str] | None = None


def settings_for_start(manager: Any) -> tuple[str, str]:
    """``(path, collection)`` for a knowledge base that is starting, remembered for :func:`refuse_if_changed`."""
    global _started_with
    _started_with = (manager, configured_path(manager), configured_collection(manager))
    return _started_with[1:]


def refuse_if_changed(manager: Any) -> None:
    """Raise when *manager*'s path or name changed after this process's knowledge base started.

    The knowledge base keeps the store it opened, so a wipe would clear Redis and another store.
    """
    if _started_with is None or _started_with[0] is not manager:
        return
    if _started_with[1:] != (configured_path(manager), configured_collection(manager)):
        raise VectorsWouldBeHidden(
            "The memory.chromadb settings changed after the knowledge base started, so it still uses the previous "
            "store. Restart the backend first. Nothing was changed."
        )


def hnsw_settings(manager: Any) -> tuple[str, int, int, int]:
    """``(space, construction_ef, search_ef, M)`` for a new collection; the defaults suit 545K+ vectors (#72)."""

    def read(name: str, default: Any) -> Any:
        return manager.get_nested(f"memory.chromadb.hnsw.{name}", default) or default

    construction_ef, search_ef, m = read("construction_ef", 300), read("search_ef", 100), read("M", 32)
    return str(read("space", "cosine")), int(construction_ef), int(search_ef), int(m)


def is_default_store(path: str) -> bool:
    """Whether *path* opens the default store: the same spelling or directory, or a ChromaDB server."""
    from utils.chromadb_client import chromadb_endpoint

    if chromadb_endpoint(path) == chromadb_endpoint(DEFAULT_PATH):
        return True  # the same path, or a server, which ignores the path
    return chromadb_store_dir(path).resolve() == chromadb_store_dir(DEFAULT_PATH).resolve()


def holds_store(path: str) -> bool:
    """Whether a local store exists at *path*; asking never creates one."""
    return (chromadb_store_dir(path) / "chroma.sqlite3").is_file()


def is_another_store(path: str) -> bool:
    """Whether *path* opens a store other than an existing default one. Never creates either."""
    return not is_default_store(path) and holds_store(DEFAULT_PATH)


async def refuse_if_default_store_holds_data(path: str, collections: Iterable[str]) -> None:
    """Raise when *path* is not the default store and that one still holds the knowledge base's vectors.

    Deletes and moves nothing. *collections* are the names the knowledge base uses now; the default name is
    always checked too. A copy at the new path does not lift the refusal, because the two could differ. A
    default store that cannot be read raises as well: unknown is not empty.
    """
    if not await asyncio.to_thread(is_another_store, path):
        return
    from knowledge.backends import get_async_default_client

    client = await get_async_default_client(db_path=DEFAULT_PATH)
    held = []
    for name in dict.fromkeys([DEFAULT_COLLECTION, *collections]):
        collection = await client.get_collection_or_none(name)
        if collection is not None and (count := int(await collection.count())):
            held.append(f"{name} ({count} vectors)")
    if held:
        raise VectorsWouldBeHidden(
            f"memory.chromadb.path is {path!r}, but the default store {DEFAULT_PATH!r} still holds "
            f"{', '.join(held)}. The knowledge base will not start on the new path, because it would look "
            "empty. Set the path back to the default, or move these collections first (a copy is not enough). "
            "Nothing was changed."
        )


async def _check_renamed_collection(path: str, name: str) -> None:
    """Raise when *name* does not exist while the default collection holds vectors; warn when it holds fewer.

    An existing collection is accepted, even an empty one: the index migration fills a new name and keeps the
    old collection, and the approved wipe empties the named one. The count is only a hint: a stale copy gets
    no warning once enough entries were deleted from the old collection.
    """
    from knowledge.backends import get_async_default_client

    client = await get_async_default_client(db_path=path)
    default = await client.get_collection_or_none(DEFAULT_COLLECTION)
    left = int(await default.count()) if default is not None else 0
    if not left:
        return
    named = await client.get_collection_or_none(name)
    if named is None:
        raise VectorsWouldBeHidden(
            f"memory.chromadb.collection_name is {name!r}, which does not exist, while {DEFAULT_COLLECTION!r} "
            f"holds {left} vectors. The knowledge base will not start, because it would look empty. Set the "
            f"name back to {DEFAULT_COLLECTION!r}; to use another name, migrate the index to it before setting it. "
            "Nothing was changed."
        )
    count = int(await named.count())
    if count < left:
        logger.warning(
            "Knowledge base collection %s holds %d vectors, but %s holds %d: entries added after a migration may "
            "be missing from it",
            name,
            count,
            DEFAULT_COLLECTION,
            left,
        )


async def refuse_if_vectors_would_be_hidden(path: str, configured: str, bound: str) -> None:
    """The knowledge base's check before it opens its store.

    *bound* is the collection it will use: the active embedding space's when one was switched to, else *configured*.
    """
    await refuse_if_default_store_holds_data(path, [bound, configured])
    if bound == configured != DEFAULT_COLLECTION:
        await _check_renamed_collection(path, configured)
