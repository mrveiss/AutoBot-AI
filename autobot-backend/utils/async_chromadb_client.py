# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Async ChromaDB Client Wrapper

Provides async-compatible wrappers for ChromaDB operations to prevent
event loop blocking in async functions.

Issue #369: ChromaDB operations (add, query, upsert, get, delete) are synchronous
and block the event loop when called from async contexts. This module wraps
all blocking operations with asyncio.to_thread() for proper async handling.

Usage:
    from utils.async_chromadb_client import (
from autobot_shared.logging_manager import get_logger
        get_async_chromadb_client,
        AsyncChromaCollection
    )

    # Get async client
    client = await get_async_chromadb_client()

    # Get async collection wrapper
    collection = await client.get_or_create_collection("my_collection")

    # All operations are now async
    await collection.add(ids=["1"], documents=["doc"], embeddings=[[0.1, 0.2]])
    results = await collection.query(query_embeddings=[[0.1, 0.2]], n_results=5)
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Tuple

from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config as _ssot_config
from utils.chromadb_auth import chroma_client_auth_kwargs
from utils.leased_chroma import delete_if_empty, lease_client

if TYPE_CHECKING:
    import chromadb  # noqa: F401

# Issue #3094: Use SSOT config port so the default (8100) matches Ansible deployment.
# Host remains os.getenv-based: empty string = use local PersistentClient (dev mode).
_CHROMADB_HOST = _ssot_config.vm.chromadb
_CHROMADB_PORT = _ssot_config.port.chromadb
# Issue #12513: whether server auth (CHROMA_SERVER_AUTHN_*) is configured.
# Folded into the client cache key so a deploy that later sets the token
# rebuilds the client instead of reusing a pre-auth cached instance.
_CHROMADB_AUTH_ENABLED = bool(_ssot_config.misc.chromadb_auth_token)

logger = get_logger(__name__)

# Issue #380: Module-level tuples for ChromaDB default includes
_DEFAULT_QUERY_INCLUDE = ["documents", "metadatas", "distances"]
# #23426: no embeddings by default (a vector per row is the expensive part); a caller that needs them asks.
_DEFAULT_GET_INCLUDE = ["documents", "metadatas"]


class AsyncChromaCollection:
    """
    Async wrapper for ChromaDB Collection.

    Wraps all blocking ChromaDB collection operations with asyncio.to_thread()
    to prevent event loop blocking in async contexts.

    All methods mirror the synchronous ChromaDB Collection API but are async.
    """

    def __init__(self, collection: Any):
        """Initialize async wrapper around a ChromaDB collection."""
        self._collection = collection

    @property
    def name(self) -> str:
        """Get collection name."""
        return self._collection.name

    @property
    def metadata(self) -> Dict[str, Any] | None:
        """Get collection metadata."""
        return self._collection.metadata

    async def count(self) -> int:
        """Get the number of items in the collection (async)."""
        return await asyncio.to_thread(self._collection.count)

    async def add(
        self,
        ids: List[str],
        embeddings: List[List[float]] | None = None,
        metadatas: List[Dict[str, Any]] | None = None,
        documents: List[str] | None = None,
    ) -> None:
        """
        Add items to the collection (async).

        Args:
            ids: List of unique IDs for the items
            embeddings: Optional list of embedding vectors
            metadatas: Optional list of metadata dicts
            documents: Optional list of document strings

        #6514: if the collection metadata declares an embedding-provenance
        tag (model_name + dim), this guard rejects writes whose vector
        dim doesn't match. Stops silent cross-model contamination at the
        chokepoint instead of letting it land in the index and
        corrupt cosine-distance recall at query time.

        Untagged (legacy) collections fall through unchanged — the guard
        only fires when a writer-side caller has tagged the collection.
        """
        if embeddings is not None:
            from autobot_shared.embedding_provenance import (
                provenance_from_metadata,
                validate_vectors_against_provenance,
            )

            provenance = provenance_from_metadata(self._collection.metadata)
            if provenance is not None:
                # Raises EmbeddingMismatchError (subclass of ValueError) on
                # cross-model write attempts. Caller catches the type or
                # the existing `except ValueError:` block degrades it.
                validate_vectors_against_provenance(embeddings, provenance)

        await asyncio.to_thread(
            self._collection.add,
            ids=ids,
            embeddings=embeddings,
            metadatas=metadatas,
            documents=documents,
        )

    async def query(
        self,
        query_embeddings: List[List[float]] | None = None,
        query_texts: List[str] | None = None,
        n_results: int = 10,
        where: Dict[str, Any] | None = None,
        where_document: Dict[str, Any] | None = None,
        include: List[str] | None = None,
    ) -> Dict[str, Any]:
        """
        Query the collection for similar items (async).

        Args:
            query_embeddings: List of query embedding vectors
            query_texts: List of query text strings (alternative to embeddings)
            n_results: Number of results to return
            where: Optional metadata filter
            where_document: Optional document content filter
            include: Fields to include in results (documents, metadatas, distances)

        Returns:
            Dict with query results including ids, documents, metadatas, distances
        """
        if include is None:
            include = _DEFAULT_QUERY_INCLUDE  # Issue #380: use module constant

        return await asyncio.to_thread(
            self._collection.query,
            query_embeddings=query_embeddings,
            query_texts=query_texts,
            n_results=n_results,
            where=where,
            where_document=where_document,
            include=include,
        )

    async def query_batch(
        self,
        query_embeddings: List[List[float]],
        n_results: int = 10,
        where: Dict[str, Any] | None = None,
        where_document: Dict[str, Any] | None = None,
        include: List[str] | None = None,
    ) -> Dict[str, Any]:
        """Batch vector search — all embeddings in a single ChromaDB call.

        Issue #8153: eliminates per-query thread dispatch overhead. ChromaDB
        returns nested-list results: results["ids"][i] is the hit-list for
        query i. Callers must slice the returned dict by query index.

        Args:
            query_embeddings: N query vectors; each is a list[float].
            n_results: Number of results per query.
            where: Optional metadata filter applied to every query.
            where_document: Optional document content filter.
            include: Fields to include (default: documents, metadatas, distances).

        Returns:
            Dict with nested lists, one inner list per query vector.
        """
        if include is None:
            include = _DEFAULT_QUERY_INCLUDE
        return await asyncio.to_thread(
            self._collection.query,
            query_embeddings=query_embeddings,
            n_results=n_results,
            where=where,
            where_document=where_document,
            include=include,
        )

    async def get(
        self,
        ids: List[str] | None = None,
        where: Dict[str, Any] | None = None,
        where_document: Dict[str, Any] | None = None,
        include: List[str] | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> Dict[str, Any]:
        """
        Get items from the collection by ID or filter (async).

        Args:
            ids: Optional list of IDs to retrieve
            where: Optional metadata filter
            where_document: Optional document content filter
            include: Fields to include in results
            limit: Maximum number of results
            offset: Number of results to skip

        Returns:
            Dict with matching items
        """
        if include is None:
            include = _DEFAULT_GET_INCLUDE  # Issue #380: use module constant

        return await asyncio.to_thread(
            self._collection.get,
            ids=ids,
            where=where,
            where_document=where_document,
            include=include,
            limit=limit,
            offset=offset,
        )

    async def update(
        self,
        ids: List[str],
        embeddings: List[List[float]] | None = None,
        metadatas: List[Dict[str, Any]] | None = None,
        documents: List[str] | None = None,
    ) -> None:
        """
        Update items in the collection (async).

        Args:
            ids: List of IDs to update
            embeddings: Optional new embeddings
            metadatas: Optional new metadata
            documents: Optional new documents
        """
        await asyncio.to_thread(
            self._collection.update,
            ids=ids,
            embeddings=embeddings,
            metadatas=metadatas,
            documents=documents,
        )

    async def upsert(
        self,
        ids: List[str],
        embeddings: List[List[float]] | None = None,
        metadatas: List[Dict[str, Any]] | None = None,
        documents: List[str] | None = None,
    ) -> None:
        """
        Upsert (insert or update) items in the collection (async).

        Args:
            ids: List of IDs
            embeddings: Optional embeddings
            metadatas: Optional metadata
            documents: Optional documents
        """
        await asyncio.to_thread(
            self._collection.upsert,
            ids=ids,
            embeddings=embeddings,
            metadatas=metadatas,
            documents=documents,
        )

    async def delete(
        self,
        ids: List[str] | None = None,
        where: Dict[str, Any] | None = None,
        where_document: Dict[str, Any] | None = None,
    ) -> None:
        """
        Delete items from the collection (async).

        Args:
            ids: Optional list of IDs to delete
            where: Optional metadata filter for deletion
            where_document: Optional document content filter
        """
        await asyncio.to_thread(
            self._collection.delete,
            ids=ids,
            where=where,
            where_document=where_document,
        )

    async def peek(self, limit: int = 10) -> Dict[str, Any]:
        """Peek at the first N items in the collection (async)."""
        return await asyncio.to_thread(self._collection.peek, limit=limit)

    async def modify(
        self,
        name: str | None = None,
        metadata: Dict[str, Any] | None = None,
    ) -> None:
        """Modify collection name or metadata (async)."""
        await asyncio.to_thread(
            self._collection.modify,
            name=name,
            metadata=metadata,
        )


class AsyncChromaClient:
    """
    Async wrapper for ChromaDB client (HttpClient or PersistentClient).

    Provides async methods for collection management operations.
    """

    def __init__(self, client: Any):
        """Initialize async wrapper around a ChromaDB client."""
        self._client = client
        self._collection_cache: Dict[str, AsyncChromaCollection] = {}

    async def list_collections(self) -> List[str]:
        """List all collection names (async)."""
        collections = await asyncio.to_thread(self._client.list_collections)
        return [c.name for c in collections]

    async def get_collection(
        self,
        name: str,
        embedding_function: Any | None = None,
    ) -> AsyncChromaCollection:
        """
        Get an existing collection by name (async).

        Args:
            name: Collection name
            embedding_function: Optional embedding function

        Returns:
            AsyncChromaCollection wrapper
        """
        if name in self._collection_cache:
            return self._collection_cache[name]

        collection = await asyncio.to_thread(
            self._client.get_collection,
            name=name,
            embedding_function=embedding_function,
        )
        async_collection = AsyncChromaCollection(collection)
        self._collection_cache[name] = async_collection
        return async_collection

    async def get_collection_or_none(
        self,
        name: str,
        embedding_function: Any | None = None,
    ) -> "AsyncChromaCollection | None":
        """Return the collection if it exists, or ``None`` — never create it (#13920).

        Read and delete paths were calling ``get_or_create_collection``, so
        merely *querying* an entity KB that never had anything ingested left a
        permanent empty collection behind. On one deployment that was 32 of 37
        collections, which both buries the Explorer and hides a real signal: a
        KB that should have content and does not becomes indistinguishable from
        one that was queried once.

        Absence is reported as ``None``; every other failure still raises.
        Collapsing a connection error into ``None`` would make an unreachable
        ChromaDB look exactly like an empty one, and callers here treat ``None``
        as "no results" — the outage would surface as silently empty answers.

        Always looked up again: a cached handle outlives a collection removed elsewhere (#24541).
        """
        # Local import: chromadb is deliberately lazy here (#3016, ~1s to import).
        # By the time this runs the client exists, so the module is already
        # loaded and this costs a dict lookup.
        from chromadb.errors import NotFoundError  # noqa: PLC0415

        try:
            collection = await asyncio.to_thread(
                self._client.get_collection, name=name, embedding_function=embedding_function
            )
        except NotFoundError:
            # Never existed, or dropped since it was cached; either way it is absent.
            self._collection_cache.pop(name, None)
            return None
        cached = self._collection_cache.get(name)
        if cached is not None and cached._collection.id == collection.id:
            return cached  # it may hold the embedding function of an earlier caller
        handle = self._collection_cache[name] = AsyncChromaCollection(collection)
        return handle

    async def get_or_create_collection(
        self,
        name: str,
        metadata: Dict[str, Any] | None = None,
        embedding_function: Any | None = None,
    ) -> AsyncChromaCollection:
        """
        Get or create a collection (async).

        Args:
            name: Collection name
            metadata: Optional collection metadata (including HNSW params)
            embedding_function: Optional embedding function

        Returns:
            AsyncChromaCollection wrapper
        """
        if name in self._collection_cache:
            return self._collection_cache[name]

        collection = await asyncio.to_thread(
            self._client.get_or_create_collection,
            name=name,
            metadata=metadata,
            embedding_function=embedding_function,
        )
        async_collection = AsyncChromaCollection(collection)
        self._collection_cache[name] = async_collection
        return async_collection

    async def create_collection(
        self,
        name: str,
        metadata: Dict[str, Any] | None = None,
        embedding_function: Any | None = None,
    ) -> AsyncChromaCollection:
        """
        Create a new collection (async).

        Args:
            name: Collection name
            metadata: Optional collection metadata
            embedding_function: Optional embedding function

        Returns:
            AsyncChromaCollection wrapper
        """
        collection = await asyncio.to_thread(
            self._client.create_collection,
            name=name,
            metadata=metadata,
            embedding_function=embedding_function,
        )
        async_collection = AsyncChromaCollection(collection)
        self._collection_cache[name] = async_collection
        return async_collection

    async def delete_collection(self, name: str) -> None:
        """Delete a collection (async)."""
        await asyncio.to_thread(self._client.delete_collection, name=name)
        self._collection_cache.pop(name, None)

    async def delete_collection_if_empty(self, name: str) -> int:
        """Delete *name* only if it holds no vectors; returns the count seen (0 = deleted).

        Runs under the collection's exclusive write lease (``utils.leased_chroma``), so no write can land between
        the count and the delete. Raises ``CollectionLeaseUnavailable`` when a writer holds it: did not run.
        """
        worker = asyncio.ensure_future(asyncio.to_thread(delete_if_empty, self._client, name))
        # Evict when the worker really finishes (loop thread, success or failure), not when the caller
        # stops waiting: a cancelled caller must not leave a handle for a collection the worker deletes.
        worker.add_done_callback(lambda done: self._evict_after_delete(name, done))
        return await asyncio.shield(worker)

    def _evict_after_delete(self, name: str, worker: "asyncio.Future[int]") -> None:
        """Drop the cached handle for *name*; mark the worker's outcome retrieved so none is logged unseen."""
        self._collection_cache.pop(name, None)
        if not worker.cancelled():
            worker.exception()

    async def heartbeat(self) -> int:
        """Check if the client is alive (async)."""
        return await asyncio.to_thread(self._client.heartbeat)

    async def reset(self) -> bool:
        """Reset the database (async). Only works if allow_reset=True."""
        result = await asyncio.to_thread(self._client.reset)
        self._collection_cache.clear()
        return result


# Module-level client cache for singleton pattern.
# Key: (endpoint_or_path, allow_reset, anonymized_telemetry, auth_enabled) —
# #10625/#12513 fold the settings into the key so a different-settings request
# builds the right client.
_async_client_cache: Dict[Tuple[str, bool, bool, bool], AsyncChromaClient] = {}


_client_build_lock = threading.Lock()  # not an asyncio.Lock, which belongs to one event loop


def _open_http_client(anonymized_telemetry: bool) -> Any:
    """A client of the ChromaDB server; it connects on construction."""
    # Issue #3016: lazy import — chromadb is heavy (~1s import)
    import chromadb  # noqa: F811
    from chromadb.config import Settings as ChromaSettings

    settings = ChromaSettings(anonymized_telemetry=anonymized_telemetry, **chroma_client_auth_kwargs())
    client = chromadb.HttpClient(host=_CHROMADB_HOST, port=_CHROMADB_PORT, settings=settings)
    logger.info("Async ChromaDB HTTP client connected to %s:%s", _CHROMADB_HOST, _CHROMADB_PORT)
    return lease_client(client)


def _open_client(cache_key: tuple, db_path: str, allow_reset: bool, telemetry: bool) -> AsyncChromaClient:
    """Build and cache the client, off the event loop (#24364); a second first caller waits for that one."""
    with _client_build_lock:
        if cache_key not in _async_client_cache:
            if _CHROMADB_HOST:
                sync_client = _open_http_client(telemetry)
            else:
                # Local store. #18789: reuse the sync client's single local open (repairs once per path + one
                # PersistentClient per path), at the folder the sync client resolves.
                from utils.chromadb_client import chromadb_endpoint, get_chromadb_client

                chroma_path = Path(chromadb_endpoint(db_path))
                sync_client = get_chromadb_client(str(chroma_path), allow_reset, telemetry)
                logger.info("Async ChromaDB persistent client at: %s", chroma_path)
            _async_client_cache[cache_key] = AsyncChromaClient(sync_client)
        return _async_client_cache[cache_key]


async def get_async_chromadb_client(
    db_path: str = "",
    allow_reset: bool = False,
    anonymized_telemetry: bool = False,
) -> AsyncChromaClient:
    """
    Get or create an async ChromaDB client (singleton per key).

    Uses remote HttpClient when AUTOBOT_CHROMADB_HOST is set, otherwise
    falls back to local PersistentClient.

    Args:
        db_path: Path for local PersistentClient (ignored when remote)
        allow_reset: Whether to allow database resets (default: False)
        anonymized_telemetry: Whether to enable telemetry (default: False)

    Returns:
        AsyncChromaClient wrapper for async operations
    """
    cache_key = (
        f"http://{_CHROMADB_HOST}:{_CHROMADB_PORT}" if _CHROMADB_HOST else db_path,
        allow_reset,
        anonymized_telemetry,
        _CHROMADB_AUTH_ENABLED,
    )
    if cache_key in _async_client_cache:
        return _async_client_cache[cache_key]

    try:
        return await asyncio.to_thread(_open_client, cache_key, db_path, allow_reset, anonymized_telemetry)
    except Exception as e:
        logger.error("Failed to initialize async ChromaDB client: %s", e)
        raise


def wrap_collection_async(collection: Any) -> AsyncChromaCollection:
    """
    Wrap an existing synchronous collection for async use.

    Use this when you already have a collection instance and need
    to convert it to async operations.

    Args:
        collection: Synchronous ChromaDB collection

    Returns:
        AsyncChromaCollection wrapper
    """
    return AsyncChromaCollection(collection)
