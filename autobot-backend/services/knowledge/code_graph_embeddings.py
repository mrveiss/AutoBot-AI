# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which code-graph nodes need an embedding call, and the calls themselves (#23514).

A file is read again when it changed, when the hash cache was discarded, or when an earlier run did not finish it.
Most of its units still have the text they were embedded from, so their stored vector is reused. The collection is
the record of that text: the call site line at its end is left out of the comparison, as the line-range refresh
already rewrites it without embedding (#13509). The embedding model is called only for text the graph does not hold.
"""

import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from autobot_shared.logging_manager import get_logger
from services.knowledge.code_graph_records import _node_document, _node_metadata

logger = get_logger(__name__)

_LINE_SUFFIX = re.compile(r" line \d+$")


@dataclass
class NodeVector:
    """One node's embedding: ``vector`` is None when the model failed for it."""

    vector: "list[float] | None" = None
    reused: bool = False
    current: bool = False  # the stored record already equals what would be written: nothing to write


async def _stored_nodes(read: Callable[..., Awaitable[Any]], ids: list[str]) -> dict[str, tuple]:
    """``{id: (document, metadata, vector)}`` of the *ids* the collection holds; empty when it cannot be read."""
    try:
        found = await read(ids=ids, include=["documents", "metadatas", "embeddings"])
        vectors = found.get("embeddings")  # an array: never test its truth value
        if vectors is None:
            return {}
        rows = zip(found.get("documents") or [], found.get("metadatas") or [], vectors)
        return dict(zip(found.get("ids") or [], rows))
    except Exception as exc:
        logger.warning("code_indexer: stored embeddings could not be read, embedding again: %s", exc)
        return {}


def _reuse(stored: "tuple | None", document: str, metadata: dict) -> "NodeVector | None":
    """The stored vector when it was computed from *document* (line number aside), else None."""
    if stored is None:
        return None
    held_document, held_metadata, vector = stored
    if not held_document or _LINE_SUFFIX.sub("", held_document) != _LINE_SUFFIX.sub("", document):
        return None
    current = held_document == document and held_metadata == metadata
    return NodeVector([float(value) for value in vector], reused=True, current=current)


def _embed_one(model: Any, text: str) -> "list[float] | None":
    try:
        return model.get_text_embedding(text)
    except Exception as exc:
        logger.error("Failed to embed %r: %s", text, exc)
        return None


def _embed_all(model: Any, texts: list[str]) -> "list[list[float] | None]":
    """Embed *texts* through the model's batch call; one by one when it has none or the batch fails."""
    batch = getattr(model, "get_text_embedding_batch", None)
    if batch is not None and len(texts) > 1:
        try:
            vectors = batch(texts)
            if isinstance(vectors, list) and len(vectors) == len(texts):
                return vectors
        except Exception as exc:
            logger.warning("code_indexer: batch embedding of %d texts failed, one by one: %s", len(texts), exc)
    return [_embed_one(model, text) for text in texts]


async def plan_node_vectors(
    read: Callable[..., Awaitable[Any]],
    model: Any,
    nodes: list[dict],
    rel_path: str,
    source_id: str,
    reuse: bool,
) -> list[NodeVector]:
    """The vector of each of *nodes*, in order. ``reuse=False`` (a forced run) embeds every one."""
    documents = [_node_document(node, rel_path) for node in nodes]
    stored = await _stored_nodes(read, [node["id"] for node in nodes]) if reuse and nodes else {}
    plans = [
        _reuse(stored.get(node["id"]), document, _node_metadata(node, rel_path, source_id))
        for node, document in zip(nodes, documents)
    ]
    missing = [index for index, plan in enumerate(plans) if plan is None]
    vectors = await asyncio.to_thread(_embed_all, model, [documents[i] for i in missing]) if missing else []
    for index, vector in zip(missing, vectors):
        plans[index] = NodeVector(vector)
    return plans
