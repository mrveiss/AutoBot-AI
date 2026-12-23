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
from services.knowledge.code_graph_scope import graph_where, is_scoped_record
from utils.chroma_paging import METADATA_PAGE_SIZE, fold_pages, gather_pages

logger = get_logger(__name__)

#: Fails at import if the declaration that makes these deletes approval-free is gone.
SYSTEM_OF_RECORD = system_of_record("code_index")

#: Ids per ``delete`` call; the one SQLite-safe limit, shared with ``chromadb_storage._delete_source_documents``.
DELETE_BATCH_SIZE = DEFAULT_CODEBASE_INDEX_DELETE_BATCH_SIZE
_PRUNABLE_KINDS = ("node", "edge")
#: Provenance metadata that changes on every run without the graph changing.
_VOLATILE_PROVENANCE_KEYS = ("indexed_at",)
#: A call whose target node was pruned: what ``resolve_call`` records when nothing matches.
_UNRESOLVED = {"target_id": "", "resolved": False, "origin": "inferred", "candidate_count": 0}

Read = Callable[..., Awaitable[Any]]
Write = Callable[..., Awaitable[None]]
Stored = list[tuple[str, dict]]


def produced_ids(extracted: dict) -> set[str]:
    """Every node and edge record id one file's extraction produces."""
    nodes = {node["id"] for node in extracted["nodes"]}
    return nodes | {edge_id(edge["source"], edge["target_name"]) for edge in extracted["edges"]}


async def _stored_records(read: Read, source_id: str, *clauses: dict) -> list[tuple[str, dict]]:
    """``(id, metadata)`` of the source's node and edge records matching *clauses*; provenance is never listed.

    A legacy edge keeps its caller's node id under ``source_id``, so the ``where`` alone could select it.
    """
    found = await gather_pages(read, where=graph_where(source_id, *clauses), include=["metadatas"])
    pairs = zip(found.get("ids") or [], found.get("metadatas") or [])
    return [(rid, meta) for rid, meta in pairs if _is_prunable(meta)]


def _is_prunable(meta: dict | None) -> bool:
    """True for a scoped node or edge record, the only kinds a prune may remove."""
    return is_scoped_record(meta) and meta.get("record_type") in _PRUNABLE_KINDS


async def _stored_paths(read: Read, source_id: str) -> set[str]:
    """The distinct ``source_path`` values of the source's records; no page is kept once its paths are taken."""

    def add(paths: set[str], page: Any) -> set[str]:
        metadatas = page.get("metadatas") or []
        paths.update(meta["source_path"] for meta in metadatas if _is_prunable(meta) and meta.get("source_path"))
        return paths

    where = graph_where(source_id)
    return await fold_pages(
        read, page_size=METADATA_PAGE_SIZE, fold=add, initial=set(), where=where, include=["metadatas"]
    )


async def _records_of_paths(read: Read, source_id: str, rel_paths: list[str]) -> Stored:
    """The source's node and edge records of *rel_paths* only, asked for in batches."""
    stored: Stored = []
    for start in range(0, len(rel_paths), DELETE_BATCH_SIZE):
        named = {"source_path": {"$in": rel_paths[start : start + DELETE_BATCH_SIZE]}}
        stored += await _stored_records(read, source_id, named)
    return stored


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
        self,
        read: Read,
        write: Write,
        collection: Any,
        source_id: str,
        forget: Callable[[str], None] = lambda _p: None,  # a file whose records are removed: index it from scratch
        relink: Callable[[str], None] = lambda _p: None,  # a caller to resolve again, its embeddings kept
    ) -> None:
        self._read, self._write, self._collection, self._source_id = read, write, collection, source_id
        self._forget, self._relink = forget, relink

    async def keep_stored_provenance(self, record_id: str, document: str, metadata: dict) -> bool:
        """True when the stored provenance record already has *document* and needs no embedding (#23514)."""
        return await refresh_stored_provenance(
            self._read, self._write, self._collection.update, record_id, document, metadata
        )

    async def _remove(self, stale: list[tuple[str, dict]], what: str) -> set[str]:
        """Delete *stale*, first unlinking the calls into its nodes; returns the files whose calls were unlinked."""
        if not stale:
            return set()
        nodes = {rid for rid, meta in stale if meta["record_type"] == "node"}
        callers = await self._unlink_callers(sorted(nodes), {rid for rid, _ in stale})
        _log_prune(self._source_id, what, await _delete_records(self._write, self._collection.delete, stale))
        return callers

    async def _unlink_callers(self, node_ids: list[str], going: set[str]) -> set[str]:
        """Mark the calls into *node_ids* unresolved and queue each caller to be resolved again."""
        callers = await self._relink_ambiguous_callers(node_ids, going)
        for start in range(0, len(node_ids), DELETE_BATCH_SIZE):
            targets = {"target_id": {"$in": node_ids[start : start + DELETE_BATCH_SIZE]}}
            found = await _stored_records(self._read, self._source_id, targets)
            edges = [(rid, meta) for rid, meta in found if rid not in going]
            if not edges:
                continue
            paths = {meta["source_path"] for _, meta in edges}
            for rel_path in paths:
                self._relink(rel_path)
            callers |= paths
            await self._mark_unresolved(edges)
        return callers

    async def _relink_ambiguous_callers(self, node_ids: list[str], going: set[str]) -> set[str]:
        """Queue the files whose ambiguous calls name a removed node: fewer candidates may now resolve them.

        An ambiguous edge has no ``target_id``, so it is found by name. Its metadata stays until that run.
        """
        names = sorted({rid.rsplit(".", 1)[-1] for rid in node_ids})
        paths: set[str] = set()
        for start in range(0, len(names), DELETE_BATCH_SIZE):
            named = {"target_name": {"$in": names[start : start + DELETE_BATCH_SIZE]}}
            found = await _stored_records(self._read, self._source_id, named, {"origin": {"$eq": "ambiguous"}})
            paths |= {meta["source_path"] for rid, meta in found if rid not in going}
        for rel_path in paths:
            self._relink(rel_path)
        return paths

    async def _mark_unresolved(self, edges: Stored) -> None:
        """Rewrite *edges* in batches: a much-called function has more callers than one write may carry."""
        for start in range(0, len(edges), DELETE_BATCH_SIZE):
            batch = edges[start : start + DELETE_BATCH_SIZE]
            metadatas = [{**meta, **_UNRESOLVED} for _, meta in batch]
            await self._write(self._collection.update, ids=[rid for rid, _ in batch], metadatas=metadatas)

    async def prune_file(self, rel_path: str, extracted: dict, result: Any, known_ids: set | None = None) -> bool:
        """Remove *rel_path*'s stored records that its new extraction no longer produces.

        Stale node ids leave *known_ids*, also when the delete failed part-way: no later call may resolve to them.
        True when a call of this same file pointed at one, so the file's calls must be resolved again.

        A failed prune is recorded on *result*, which makes the indexer forget the file's hash so the next run
        retries it; it never fails the file's own indexing.
        """
        keep, gone = produced_ids(extracted), set()

        async def pick() -> Stored:
            where = {"source_path": {"$eq": rel_path}}
            stored = await _stored_records(self._read, self._source_id, where)
            stale = [(rid, meta) for rid, meta in stored if rid not in keep]
            gone.update(rid for rid, meta in stale if meta["record_type"] == "node")
            return stale

        callers = await self._guarded(result, rel_path, pick, f"file {rel_path}")
        if known_ids is not None:
            known_ids -= gone
        return rel_path in callers

    async def prune_missing_files(self, root_dir: str, live_paths: set[str], result: Any) -> None:
        """Remove the records of files that are no longer in the tree.

        The walk that built *live_paths* skips a directory it cannot read, so a path missing from it is only a
        candidate: a record goes only when its file is also absent on disk. An empty walk prunes nothing: an
        unreadable or missing checkout looks the same as a source with no code, and wiping the graph on that
        evidence is not recoverable without a full re-embed. Each missing path is passed to the indexer's
        ``forget`` BEFORE its records are deleted, so even a partly failed delete cannot hash-skip a restored file.
        """
        if not live_paths:
            logger.warning("code graph prune: source %s has no indexable files, keeping its records", self._source_id)
            return

        async def pick() -> Stored:
            candidates = await _stored_paths(self._read, self._source_id) - live_paths
            missing = sorted(await asyncio.to_thread(_missing_on_disk, Path(root_dir), candidates))
            for rel_path in missing:
                self._forget(rel_path)
            return await _records_of_paths(self._read, self._source_id, missing)

        await self._guarded(result, "the source", pick, "deleted files")

    async def _guarded(self, result: Any, label: str, pick: Callable[[], Awaitable[Stored]], what: str) -> set[str]:
        """Prune what *pick* selects; a failure other than a lost claim is recorded on *result*."""
        try:
            return await self._remove(await pick(), what)
        except WriteFenced:
            raise
        except Exception as exc:
            logger.warning("code graph prune of %s in source %s failed: %s", label, self._source_id, exc)
            result.errors.append(f"{label}: stale graph records not pruned: {exc}")
            return set()


def _missing_on_disk(root: Path, rel_paths: set[str]) -> set[str]:
    """The *rel_paths* with no file under *root*: the exact check the directory walk only approximates."""
    return {rel for rel in rel_paths if not (root / rel).exists()}


async def _direct(call: Callable[[], Awaitable[Any]]) -> Any:
    return await call()


class PartialGraphDelete(RuntimeError):
    """A source-graph delete stopped after *removed* records had already gone."""

    def __init__(self, removed: int, cause: Exception) -> None:
        super().__init__(f"stopped after {removed} record(s): {cause}")
        self.removed = removed


async def delete_source_graph(collection: Any, source_id: str, write: Callable[..., Awaitable[Any]] = _direct) -> int:
    """Delete every code-graph record (node, edge, provenance) of *source_id*; returns how many went.

    Called when the source itself is deleted: that user action is the approval (#23514). Other sources'
    records and the legacy unscoped rows do not match ``graph_where`` and are never named. *write* wraps each
    delete: the api layer passes ``fenced_write`` so it is marked in flight like ``_delete_source_documents``.
    """

    def read(**kwargs: Any) -> Awaitable[Any]:
        return call_collection(collection.get, **kwargs)

    found = await gather_pages(read, where=graph_where(source_id), include=["metadatas"])
    pairs = zip(found.get("ids") or [], found.get("metadatas") or [])
    ids = [rid for rid, meta in pairs if is_scoped_record(meta)]  # a legacy edge can match the where
    for start in range(0, len(ids), DELETE_BATCH_SIZE):
        batch = ids[start : start + DELETE_BATCH_SIZE]
        try:
            await write(lambda: call_collection(collection.delete, ids=batch))
        except Exception as exc:
            if not start:
                raise
            raise PartialGraphDelete(start, exc) from exc
    logger.info("code graph prune: deleted %d record(s) of deleted source %s", len(ids), source_id)
    return len(ids)


async def delete_stored_source_graph(source_id: str, write: Callable[..., Awaitable[Any]]) -> int:
    """:func:`delete_source_graph` on the shared code-graph collection; raises when that is unavailable.

    The lookup lives here, so a caller purging a source never names the graph accessor (#17254).
    """
    from api.codebase_analytics.storage import require_code_graph_collection  # noqa: PLC0415 -- heavy package init

    return await delete_source_graph(await require_code_graph_collection(), source_id, write=write)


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
