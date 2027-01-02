# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Storage utilities for codebase analytics (Redis and ChromaDB)

Issue #369: Added async ChromaDB operations to prevent event loop blocking.
"""

import re

from autobot_shared.logging_manager import get_logger
from autobot_shared.runtime_data_paths import chromadb_data_dir
from knowledge.backends import get_async_default_client, get_default_client
from knowledge.code_generations import (
    LEGACY_COLLECTION,
    RUNS_COLLECTION,
    RunRecords,
    open_code_collection,
    open_code_collection_sync,
)
from knowledge.index_embedding_space import CODE_GRAPH_COLLECTION

logger = get_logger(__name__)


async def get_redis_connection():
    """
    Get Redis connection for codebase analytics using canonical utility.

    This follows CLAUDE.md "🔴 REDIS CLIENT USAGE" policy.
    Uses DB 11 (analytics) for codebase indexing and analysis.

    Returns a SYNC Redis client for use with asyncio.to_thread().
    For async operations, call get_async_redis_client(database="analytics") directly.
    """
    # Use canonical Redis utility - returns sync client
    from autobot_shared.redis_client import get_redis_client

    redis_client = get_redis_client(database="analytics", async_client=False)
    if redis_client is None:
        logger.warning("Redis client initialization returned None, using in-memory storage")
        return None

    return redis_client


def get_code_collection(source_id: str):
    """The collection holding *source_id*'s code index (sync version, #24434).

    Note: This function is synchronous and may block the event loop.
    For async contexts, use get_code_collection_async() instead.
    """
    try:
        chroma_path = chromadb_data_dir()

        # Create persistent client with telemetry disabled using shared utility
        chroma_client = get_default_client(db_path=str(chroma_path), allow_reset=False, anonymized_telemetry=False)

        code_collection = open_code_collection_sync(chroma_client, source_id)
        logger.debug("ChromaDB code collection ready (%s items)", code_collection.count())
        return code_collection

    except Exception as e:
        logger.error("ChromaDB connection failed: %s", e)
        return None


async def get_code_collection_async(source_id: str):
    """The collection holding *source_id*'s code index (async version, #369, #24434).

    Returns:
        AsyncChromaCollection wrapper or None on failure
    """
    try:
        chroma_path = chromadb_data_dir()

        # Get async ChromaDB client
        async_client = await get_async_default_client(
            db_path=str(chroma_path), allow_reset=False, anonymized_telemetry=False
        )

        async_collection = await open_code_collection(async_client, source_id)

        # Get count asynchronously
        count = await async_collection.count()
        logger.debug("ChromaDB code collection ready (%s items)", count)
        return async_collection

    except Exception as e:
        logger.error("ChromaDB async connection failed: %s", e)
        return None


async def get_run_collection_async():
    """Where run records and live pointers are kept (#24434), or None on failure."""
    try:
        client = await get_async_default_client(
            db_path=str(chromadb_data_dir()), allow_reset=False, anonymized_telemetry=False
        )
        return RunRecords(await client.get_or_create_collection(name=RUNS_COLLECTION), client)
    except Exception as e:
        logger.error("ChromaDB run-record connection failed: %s", e)
        return None


async def get_existing_code_collection_async():
    """The old shared code collection, or None when there is nothing in it to act on. Never creates it (#22642).

    For delete paths, which must tell "nothing to purge" from "the index could not be reached":
    None means ChromaDB is not installed or the collection does not exist; any other failure raises.
    ``get_code_collection_async`` cannot say which, it returns None for every failure.
    """
    try:
        client = await get_async_default_client(
            db_path=str(chromadb_data_dir()), allow_reset=False, anonymized_telemetry=False
        )
    except ModuleNotFoundError as exc:
        if exc.name != "chromadb":
            raise
        return None
    return await client.get_collection_or_none(LEGACY_COLLECTION)


class InMemoryStorage:
    """In-memory storage fallback when Redis is unavailable"""

    def __init__(self):
        """Initialize empty in-memory data store."""
        self.data = {}

    def set(self, key: str, value: str):
        """Store a string value at the given key."""
        self.data[key] = value

    def get(self, key: str):
        """Retrieve a value by key, returns None if not found."""
        return self.data.get(key)

    def hset(self, key: str, mapping: dict):
        """Set hash fields from a dictionary mapping."""
        if key not in self.data:
            self.data[key] = {}
        self.data[key].update(mapping)

    def hgetall(self, key: str):
        """Get all hash fields and values for a key."""
        return self.data.get(key, {})

    def sadd(self, key: str, value: str):
        """Add a member to a set stored at key."""
        if key not in self.data:
            self.data[key] = set()
        self.data[key].add(value)

    def smembers(self, key: str):
        """Get all members of the set stored at key."""
        return self.data.get(key, set())

    def scan_iter(self, match: str):
        """Iterate over keys matching a glob-style pattern."""
        pattern = match.replace("*", ".*")
        for key in self.data:
            if re.match(pattern, key):
                yield key

    def delete(self, *keys):
        """Delete one or more keys from storage."""
        for key in keys:
            self.data.pop(key, None)
        return len(keys)

    def exists(self, key: str):
        """Check if a key exists in storage."""
        return key in self.data


#: The code GRAPH lives in its own collection, separate from `autobot_code`.
#:
#: #17254: the graph writer and the graph reader used to disagree about where it
#: lives, and neither shared collection is safe to host it. `autobot_code` is
#: recreated wholesale by the inventory indexer (`chromadb_storage.py`, which
#: calls `delete_collection`), and `autobot_docs` is recreated by the document
#: indexer (`doc_indexer.py`). Putting nodes and edges in either means the other
#: subsystem's next re-index destroys the graph, and the impact endpoint then
#: answers "nothing is affected" with `indexed: true` — a confident wrong answer
#: whose correctness depends on who re-indexed last.
_CODE_GRAPH_DESCRIPTION = "Code graph: resolved call nodes and edges (record_type=node|edge)"


def code_graph_collection_name() -> str:
    """The code-graph collection's name, for a module that must recognise it but never open it (#17254)."""
    return CODE_GRAPH_COLLECTION


def get_code_graph_collection():
    """The code-graph collection (sync). Mirrors get_code_collection."""
    try:
        chroma_path = chromadb_data_dir()
        chroma_client = get_default_client(db_path=str(chroma_path), allow_reset=False, anonymized_telemetry=False)
        collection = chroma_client.get_or_create_collection(
            name=CODE_GRAPH_COLLECTION,
            metadata={"description": _CODE_GRAPH_DESCRIPTION},
        )
        logger.info("ChromaDB %s collection ready (%s items)", CODE_GRAPH_COLLECTION, collection.count())
        return collection
    except Exception as e:
        logger.error("ChromaDB code-graph connection failed: %s", e)
        return None


def get_existing_code_graph_collection():
    """The code-graph collection if it already exists, else None. Never creates it.

    For read paths: a query must not bring an empty collection into being, so a graph that
    was never built stays "not indexed" instead of turning into "exists but empty".
    """
    try:
        chroma_client = get_default_client(
            db_path=str(chromadb_data_dir()), allow_reset=False, anonymized_telemetry=False
        )
        return chroma_client.get_collection(name=CODE_GRAPH_COLLECTION)
    except Exception as e:
        logger.info("ChromaDB %s collection not available for reading: %s", CODE_GRAPH_COLLECTION, e)
        return None


async def get_code_graph_collection_async():
    """The code-graph collection (async). Mirrors get_code_collection_async."""
    try:
        chroma_path = chromadb_data_dir()
        async_client = await get_async_default_client(
            db_path=str(chroma_path), allow_reset=False, anonymized_telemetry=False
        )
        collection = await async_client.get_or_create_collection(
            name=CODE_GRAPH_COLLECTION,
            metadata={"description": _CODE_GRAPH_DESCRIPTION},
        )
        count = await collection.count()
        logger.info("ChromaDB %s collection ready (%s items)", CODE_GRAPH_COLLECTION, count)
        return collection
    except Exception as e:
        logger.error("ChromaDB code-graph connection failed: %s", e)
        return None


async def require_code_graph_collection():
    """The code-graph collection, or raise. For callers that cannot proceed without it.

    Keeps the "why this collection" rationale at the collection, not at each
    call site — `knowledge_population.py` is a grandfathered file that may not
    grow (#14236), and the explanation belongs here regardless.
    """
    collection = await get_code_graph_collection_async()
    if collection is None:
        raise RuntimeError(f"{CODE_GRAPH_COLLECTION} unavailable; cannot index the code graph")
    return collection
