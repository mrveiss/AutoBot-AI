# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The node and edge records the code indexer persists, and the caller lookup over them (#13469, #21010).

Split out of ``code_indexer`` (which was past its size ceiling) so that the record shape -- including the
registry ``source_id`` every record carries -- is defined once, next to the one reader of edge records.
"""

import asyncio
import inspect
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

from autobot_shared.code_graph import ResolvedCall
from autobot_shared.logging_manager import get_logger
from services.knowledge.code_call_sites import call_site_metadata, decode_edge_metadata
from services.knowledge.code_graph_scope import CALLER_KEY, SOURCE_KEY, graph_where
from utils.chroma_paging import gather_pages

logger = get_logger(__name__)


class WriteFenced(Exception):
    """The build no longer owns its source's graph claim, so it must stop writing (#22435).

    Raised by a ``lease`` callable. It is an ``Exception`` like the indexer's failure modes, so every write site
    re-raises it explicitly rather than letting its own ``except Exception`` count it as one failed node.
    """


async def _run_collection_call(method: Any, args: tuple, kwargs: dict) -> Any:
    """Await an async collection method; run a sync one off the event loop (and await what it hands back)."""
    if inspect.iscoroutinefunction(method):
        return await method(*args, **kwargs)
    out = await asyncio.to_thread(method, *args, **kwargs)
    return await out if inspect.isawaitable(out) else out


async def drained(call: Awaitable[Any]) -> Any:
    """Await *call* so that cancelling the caller still waits for it to finish (#22435).

    A cancelled ``await asyncio.to_thread(...)`` returns while its thread keeps running. Without the wait the
    caller's ``finally`` releases the build's claim with a write still in flight, which then lands after a
    replacement build owns the source. Waiting here makes the release follow the write.

    The wait is on ``asyncio.wait``, which never cancels the awaited task, and it is repeated for every further
    cancellation (the keepalive's, then shutdown's): a single ``gather`` would cancel the write task on the
    second one and let the claim release overtake the still-running thread. The cancellation is re-raised only
    once the write has settled; a write failure that the cancellation then hides is logged, not dropped.

    There is no timeout, on purpose: a bound would let the caller release the claim while the write still runs,
    the release-before-write this prevents. The price is a caller that stays uncancellable while the write runs;
    each cancellation that arrives meanwhile is logged as a warning, so a stuck write is not a silent hang.
    """
    task = asyncio.ensure_future(call)
    cancelled = False
    while not task.done():
        try:
            await asyncio.wait({task})
        except asyncio.CancelledError:
            cancelled = True
            if not task.done():
                logger.warning("a cancellation arrived while a graph write is still pending: still waiting for it")
    if not cancelled:
        return task.result()
    if not task.cancelled() and task.exception() is not None:
        logger.warning("a graph write failed while its build was being cancelled", exc_info=task.exception())
    raise asyncio.CancelledError


async def call_collection(
    method: Any,
    *args: Any,
    lease: "Callable[[], Awaitable[AbstractAsyncContextManager | None]] | None" = None,
    **kwargs: Any,
) -> Any:
    """Call one graph-collection method whether the collection is sync or async (#22435).

    The graph collection is ``AsyncChromaDBCollection`` (its methods are coroutines) while the unit tests and the
    legacy readers hold a plain chromadb one. ``asyncio.to_thread`` on an async method returns an un-awaited
    coroutine, so the read or write silently never ran; this runs each kind the way it must be run.

    *lease* marks a WRITE: it is awaited immediately before the call (it raises when the build no longer owns
    its source) and the call is drained if the caller is cancelled. A lease may return an async context manager
    (``index_fence.InflightWrite``): the call then runs inside it, so the write is marked in flight, atomically
    with the ownership check, until it settles, and a replacement build's claim is refused meanwhile. That closes
    the check-then-write window: a takeover can only follow a write that was already marked, never overlap it.
    """
    if lease is None:
        return await _run_collection_call(method, args, kwargs)
    scope = await lease()
    if scope is None:
        return await drained(_run_collection_call(method, args, kwargs))
    async with scope:
        return await drained(_run_collection_call(method, args, kwargs))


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


def edge_id(caller_id: str, target_name: str) -> str:
    """The record id of the edge from *caller_id* to the callee named *target_name*."""
    return f"edge::{caller_id}::{target_name}"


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
            ids.append(edge_id(caller_id, edge["target_name"]))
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

    async def read(**kwargs: Any) -> Any:
        return await call_collection(collection.get, **kwargs)

    result = await gather_pages(
        read,
        where=graph_where(source_id, {"record_type": {"$eq": "edge"}}, {"target_id": {"$eq": target_id}}),
        include=["metadatas"],
    )
    return [decode_edge_metadata(meta) for meta in result.get("metadatas") or []]
