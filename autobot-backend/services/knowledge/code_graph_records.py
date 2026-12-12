# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The node and edge records the code indexer persists, and the caller lookup over them (#13469, #21010).

Split out of ``code_indexer`` (which was past its size ceiling) so that the record shape -- including the
registry ``source_id`` every record carries -- is defined once, next to the one reader of edge records.
"""

import asyncio
from typing import Any

from autobot_shared.code_graph import ResolvedCall
from services.knowledge.code_call_sites import call_site_metadata, decode_edge_metadata
from services.knowledge.code_graph_scope import CALLER_KEY, SOURCE_KEY, graph_where


def _node_metadata(node: dict, rel_path: str, source_id: str) -> dict[str, Any]:
    """The metadata persisted for one node record.

    Shared with the #13509 refresh path, which rewrites the full record rather
    than a `line` patch — so the skip path stores exactly what a full index
    would, and the two cannot drift. ``source_id`` is the registry source (#21010).
    """
    return {
        "source": "autobot_code",
        "record_type": "node",
        SOURCE_KEY: source_id,
        "node_kind": node["kind"],
        "node_name": node["name"],
        "source_path": rel_path,
        "line": str(node.get("line", 0)),
        "parent": node.get("parent") or "",
        "origin": "extracted",
    }


def _node_document(node: dict, rel_path: str) -> str:
    """The text embedded for one node record.

    Shared with the #13509 refresh path so the two can never drift: that path
    rewrites this string when a line moves *without* re-embedding, which is only
    sound while both sides format it identically.
    """
    return f"{node['kind'].upper()} {node['name']}\n" f"File: {rel_path} line {node.get('line', 0)}"


def _build_edge_batch(
    resolved_by_caller: dict[str, list[tuple[dict, ResolvedCall]]],
    rel_path: str,
    node_embeddings: dict[str, list[float]],
    source_id: str,
) -> tuple[list[str], list[list[float]], list[str], list[dict]]:
    """Flatten resolved edges into ChromaDB upsert-shaped parallel lists.

    Edge documents are never semantically searched, so each reuses its
    caller node's already-computed embedding instead of paying for another
    embedding-model call (#13469).
    """
    ids: list[str] = []
    embeddings: list[list[float]] = []
    documents: list[str] = []
    metadatas: list[dict] = []
    for caller_id, calls in resolved_by_caller.items():
        fallback_embedding = node_embeddings.get(caller_id)
        if fallback_embedding is None:
            continue  # caller node's own upsert failed; nothing to embed the edge with
        for edge, resolved in calls:
            ids.append(f"edge::{caller_id}::{edge['target_name']}")
            embeddings.append(fallback_embedding)
            documents.append(f"CALLS {edge['target_name']}")
            metadatas.append(_build_edge_metadata(caller_id, edge, resolved, rel_path, source_id))
    return ids, embeddings, documents, metadatas


def _build_edge_metadata(
    caller_id: str, edge: dict, resolved: ResolvedCall, rel_path: str, source_id: str
) -> dict[str, Any]:
    """Build the metadata for one persisted call-edge document (#13469).

    ``target_id`` is "" (not None — ChromaDB metadata values must be scalar)
    when unresolved; ``resolved``/``candidate_count`` give callers a coverage
    count instead of the invented confidence score #13482 Q2 rejected.

    ``source_id`` is the registry source; the calling node's id is ``caller_id`` (#21010).
    """
    return {
        "source": "autobot_code",
        "record_type": "edge",
        "kind": edge["kind"],
        SOURCE_KEY: source_id,
        CALLER_KEY: caller_id,
        "target_id": resolved.target_id or "",
        "target_name": edge["target_name"],
        "origin": resolved.origin,
        "resolved": resolved.resolved,
        "candidate_count": resolved.candidate_count,
        "source_path": rel_path,
        # #13471/#21317: call-site lines within source_path (call_line, call_lines, dropped_call_sites),
        # consumed by impact analysis to report "where do I click" for every site, not the callee's def line.
        **call_site_metadata(edge),
    }


async def find_callers(collection: Any, target_id: str, source_id: str) -> list[dict[str, Any]]:
    """Return every persisted "calls" edge of *source_id* whose target resolved to *target_id* (#13469).

    The first real consumer of the persisted edge documents: an exact
    metadata lookup, not a scan of the (now-removed) CSV ``calls`` string
    nothing could parse. ``caller_id`` on each returned edge is a node id
    from the same collection, so callers can chain this to walk the graph.
    """
    result = await asyncio.to_thread(
        collection.get,
        where=graph_where(source_id, {"record_type": {"$eq": "edge"}}, {"target_id": {"$eq": target_id}}),
        include=["metadatas"],
    )
    return [decode_edge_metadata(meta) for meta in result.get("metadatas") or []]
