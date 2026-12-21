# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Remove code-graph records the indexer no longer produces; skip a provenance embed that changes nothing (#23514).

Node and edge ids are deterministic, so re-indexing a file rewrites the records it still produces. Nothing used to
remove the others: a renamed function, a removed call, a deleted file or a deleted source left their records behind
and the collection grew on every such change. This module is that removal. It touches only the records of ONE
registry source (``graph_where``), never its provenance record, and never the legacy unscoped rows -- those are
owned by ``code_graph_unscoped_cleanup`` behind an approval.
"""

from collections.abc import Awaitable, Callable
from typing import Any

from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config
from services.knowledge.code_graph_records import WriteFenced, call_collection, edge_id
from services.knowledge.code_graph_scope import graph_where

logger = get_logger(__name__)

#: Ids per ``delete`` call: ChromaDB's SQLite backend rejects a delete naming too many ids at once.
PRUNE_BATCH_SIZE = max(100, min(config.codebase_index_batch_size, 50000))  # the index writes use the same bound
_PRUNABLE_KINDS = ("node", "edge")
#: Provenance metadata that changes on every run without the graph changing.
_VOLATILE_PROVENANCE_KEYS = ("indexed_at",)

Read = Callable[..., Awaitable[Any]]
Write = Callable[..., Awaitable[None]]


def produced_ids(extracted: dict) -> set[str]:
    """Every node and edge record id one file's extraction produces."""
    nodes = {node["id"] for node in extracted["nodes"]}
    return nodes | {edge_id(edge["source"], edge["target_name"]) for edge in extracted["edges"]}


async def _stored_records(read: Read, source_id: str, *clauses: dict) -> list[tuple[str, dict]]:
    """``(id, metadata)`` of the source's node and edge records matching *clauses*; provenance is never listed."""
    found = await read(where=graph_where(source_id, *clauses), include=["metadatas"])
    pairs = zip(found.get("ids") or [], found.get("metadatas") or [])
    return [(rid, meta) for rid, meta in pairs if meta and meta.get("record_type") in _PRUNABLE_KINDS]


async def _delete_records(write: Write, delete: Callable[..., Any], stale: list[tuple[str, dict]]) -> dict[str, int]:
    """Delete *stale* in batches and return how many nodes and edges went."""
    ids = [rid for rid, _ in stale]
    for start in range(0, len(ids), PRUNE_BATCH_SIZE):
        await write(delete, ids=ids[start : start + PRUNE_BATCH_SIZE])
    return {kind: sum(1 for _, meta in stale if meta["record_type"] == kind) for kind in _PRUNABLE_KINDS}


def _log_prune(source_id: str, what: str, counts: dict[str, int]) -> None:
    logger.info(
        "code graph prune: removed %d node and %d edge record(s) of %s from source %s",
        counts["node"],
        counts["edge"],
        what,
        source_id,
    )


class GraphPruner:
    """Prunes one source's stale graph records through the indexer's own fenced read and write."""

    def __init__(self, read: Read, write: Write, collection: Any, source_id: str) -> None:
        self._read, self._write, self._collection, self._source_id = read, write, collection, source_id

    async def keep_stored_provenance(self, record_id: str, document: str, metadata: dict) -> bool:
        """True when the stored provenance record already has *document* and needs no embedding (#23514)."""
        return await refresh_stored_provenance(
            self._read, self._write, self._collection.update, record_id, document, metadata
        )

    async def _remove(self, stale: list[tuple[str, dict]], what: str) -> None:
        if stale:
            _log_prune(self._source_id, what, await _delete_records(self._write, self._collection.delete, stale))

    async def prune_file(self, rel_path: str, extracted: dict, result: Any) -> None:
        """Remove *rel_path*'s stored records that its new extraction no longer produces.

        A failed prune is recorded on *result*, which makes the indexer forget the file's hash so the next run
        retries it; it never fails the file's own indexing.
        """
        keep = produced_ids(extracted)
        where = {"source_path": {"$eq": rel_path}}
        await self._guarded(result, rel_path, where, lambda rid, meta: rid not in keep, f"file {rel_path}")

    async def prune_missing_files(self, live_paths: set[str], result: Any) -> None:
        """Remove the records of files that are no longer in the tree.

        An empty tree prunes nothing: an unreadable or missing checkout looks the same as a source with no
        code, and wiping the graph on that evidence is not recoverable without a full re-embed.
        """
        if not live_paths:
            logger.warning("code graph prune: source %s has no indexable files, keeping its records", self._source_id)
            return

        def gone(_rid: str, meta: dict) -> bool:
            return meta.get("source_path") not in live_paths

        await self._guarded(result, "the source", None, gone, "deleted files")

    async def _guarded(self, result: Any, label: str, where: dict | None, is_stale: Callable, what: str) -> None:
        try:
            clauses = (where,) if where else ()
            stored = await _stored_records(self._read, self._source_id, *clauses)
            await self._remove([(rid, meta) for rid, meta in stored if is_stale(rid, meta)], what)
        except WriteFenced:
            raise
        except Exception as exc:
            logger.warning("code graph prune of %s in source %s failed: %s", label, self._source_id, exc)
            result.errors.append(f"{label}: stale graph records not pruned: {exc}")


async def delete_source_graph(collection: Any, source_id: str) -> int:
    """Delete every code-graph record (node, edge, provenance) of *source_id*; returns how many went.

    Called when the source itself is deleted: that user action is the approval (#23514). Other sources'
    records and the legacy unscoped rows do not match ``graph_where`` and are never named.
    """
    found = await call_collection(collection.get, where=graph_where(source_id), include=[])
    ids = list(found.get("ids") or [])
    for start in range(0, len(ids), PRUNE_BATCH_SIZE):
        await call_collection(collection.delete, ids=ids[start : start + PRUNE_BATCH_SIZE])
    logger.info("code graph prune: deleted %d record(s) of deleted source %s", len(ids), source_id)
    return len(ids)


def _stable(metadata: dict) -> dict:
    return {key: value for key, value in metadata.items() if key not in _VOLATILE_PROVENANCE_KEYS}


async def refresh_stored_provenance(
    read: Read, write: Write, update: Callable[..., Any], record_id: str, document: str, metadata: dict
) -> bool:
    """True when the stored provenance record already has *document*, so no embedding is needed.

    The vector is a function of the document alone, so a record whose document is unchanged keeps its stored
    embedding: identical metadata (ignoring ``indexed_at``) writes nothing; otherwise the metadata is rewritten
    with ``update``, which never embeds. False means the document is new or missing and the caller embeds it.
    """
    stored = await read(ids=[record_id], include=["documents", "metadatas"])
    documents, metadatas = stored.get("documents") or [], stored.get("metadatas") or []
    if not documents or documents[0] != document:
        return False
    if not metadatas[0] or _stable(metadatas[0]) != _stable(metadata):
        await write(update, ids=[record_id], metadatas=[metadata])
    return True
