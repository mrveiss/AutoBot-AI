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

The code graph is a rebuildable projection of the repository files (``code_index`` in ``store_authority``), so
pruning it needs no #17038 approval.
"""

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_codebase_index import DEFAULT_CODEBASE_INDEX_DELETE_BATCH_SIZE
from autobot_shared.store_authority import system_of_record
from services.knowledge.code_graph_records import WriteFenced, call_collection, edge_id
from services.knowledge.code_graph_scope import graph_where
from utils.chroma_paging import gather_pages

logger = get_logger(__name__)

#: Fails at import if the declaration that makes these deletes approval-free is gone.
SYSTEM_OF_RECORD = system_of_record("code_index")

#: Ids per ``delete`` call; the one SQLite-safe limit, shared with ``chromadb_storage._delete_source_documents``.
DELETE_BATCH_SIZE = DEFAULT_CODEBASE_INDEX_DELETE_BATCH_SIZE
_PRUNABLE_KINDS = ("node", "edge")
#: Provenance metadata that changes on every run without the graph changing.
_VOLATILE_PROVENANCE_KEYS = ("indexed_at",)

Read = Callable[..., Awaitable[Any]]
Write = Callable[..., Awaitable[None]]
Stored = list[tuple[str, dict]]


def produced_ids(extracted: dict) -> set[str]:
    """Every node and edge record id one file's extraction produces."""
    nodes = {node["id"] for node in extracted["nodes"]}
    return nodes | {edge_id(edge["source"], edge["target_name"]) for edge in extracted["edges"]}


async def _stored_records(read: Read, source_id: str, *clauses: dict) -> list[tuple[str, dict]]:
    """``(id, metadata)`` of the source's node and edge records matching *clauses*; provenance is never listed."""
    found = await gather_pages(read, where=graph_where(source_id, *clauses), include=["metadatas"])
    pairs = zip(found.get("ids") or [], found.get("metadatas") or [])
    return [(rid, meta) for rid, meta in pairs if meta and meta.get("record_type") in _PRUNABLE_KINDS]


async def _delete_records(write: Write, delete: Callable[..., Any], stale: list[tuple[str, dict]]) -> dict[str, int]:
    """Delete *stale* in batches and return how many nodes and edges went."""
    ids = [rid for rid, _ in stale]
    for start in range(0, len(ids), DELETE_BATCH_SIZE):
        await write(delete, ids=ids[start : start + DELETE_BATCH_SIZE])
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

    def __init__(
        self, read: Read, write: Write, collection: Any, source_id: str, forget: Callable[[str], None] = lambda _p: None
    ) -> None:
        self._read, self._write, self._collection, self._source_id, self._forget = (
            read,
            write,
            collection,
            source_id,
            forget,
        )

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

        async def pick(stored: Stored) -> Stored:
            return [(rid, meta) for rid, meta in stored if rid not in keep]

        await self._guarded(result, rel_path, {"source_path": {"$eq": rel_path}}, pick, f"file {rel_path}")

    async def prune_missing_files(self, root_dir: str, live_paths: set[str], result: Any) -> None:
        """Remove the records of files that are no longer in the tree.

        The walk that built *live_paths* skips a directory it cannot read, so a path missing from it is only a
        candidate: a record goes only when its file is also absent on disk. An empty walk prunes nothing: an
        unreadable or missing checkout looks the same as a source with no code, and wiping the graph on that
        evidence is not recoverable without a full re-embed. The paths whose records went are passed to the
        ``forget`` the indexer gave this pruner, so restoring identical bytes re-indexes instead of hash-skipping.
        """
        if not live_paths:
            logger.warning("code graph prune: source %s has no indexable files, keeping its records", self._source_id)
            return
        removed: set[str] = set()

        async def pick(stored: Stored) -> Stored:
            candidates = {m.get("source_path") for _, m in stored if m.get("source_path") not in live_paths}
            missing = await asyncio.to_thread(_missing_on_disk, Path(root_dir), {c for c in candidates if c})
            removed.update(missing)
            return [(rid, meta) for rid, meta in stored if meta.get("source_path") in missing]

        if await self._guarded(result, "the source", None, pick, "deleted files"):
            for rel_path in removed:
                self._forget(rel_path)

    async def _guarded(self, result: Any, label: str, where: dict | None, pick: Callable, what: str) -> bool:
        """True when the prune completed."""
        try:
            stored = await _stored_records(self._read, self._source_id, *((where,) if where else ()))
            await self._remove(await pick(stored), what)
            return True
        except WriteFenced:
            raise
        except Exception as exc:
            logger.warning("code graph prune of %s in source %s failed: %s", label, self._source_id, exc)
            result.errors.append(f"{label}: stale graph records not pruned: {exc}")
            return False


def _missing_on_disk(root: Path, rel_paths: set[str]) -> set[str]:
    """The *rel_paths* with no file under *root*: the exact check the directory walk only approximates."""
    return {rel for rel in rel_paths if not (root / rel).exists()}


async def _direct(call: Callable[[], Awaitable[Any]]) -> Any:
    return await call()


async def delete_source_graph(collection: Any, source_id: str, write: Callable[..., Awaitable[Any]] = _direct) -> int:
    """Delete every code-graph record (node, edge, provenance) of *source_id*; returns how many went.

    Called when the source itself is deleted: that user action is the approval (#23514). Other sources'
    records and the legacy unscoped rows do not match ``graph_where`` and are never named. *write* wraps each
    delete: the api layer passes ``fenced_write`` so it is marked in flight like ``_delete_source_documents``.
    """

    def read(**kwargs: Any) -> Awaitable[Any]:
        return call_collection(collection.get, **kwargs)

    found = await gather_pages(read, where=graph_where(source_id), include=[])
    ids = list(found.get("ids") or [])
    for start in range(0, len(ids), DELETE_BATCH_SIZE):
        batch = ids[start : start + DELETE_BATCH_SIZE]
        await write(lambda: call_collection(collection.delete, ids=batch))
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
