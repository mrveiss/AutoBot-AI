# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a record refresh may send to ``collection.update`` so that nothing is embedded (#13509, #23514).

ChromaDB computes an embedding, with the collection's own embedding function, for every ``update`` that carries
documents and no embeddings. A refresh rewrites records whose vectors it wants to keep, so it sends no document
when none changed, and otherwise sends the stored vector beside each document.
"""

from collections.abc import Awaitable, Callable
from typing import Any

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


async def refresh_write_args(
    read: Callable[..., Awaitable[Any]], ids: list[str], documents: list[str]
) -> "dict[str, Any] | None":
    """The ``update`` arguments that carry *documents* for *ids* without an embedding call.

    None means a record is missing, or could not be looked up, and the file needs a full index: ``update``
    silently drops unknown ids, and wrongly assuming presence would lose the record for good.
    """
    try:
        found = await read(ids=ids, include=["documents"])
        if not set(found.get("ids") or []) >= set(ids):
            return None
        stored = dict(zip(found["ids"], found.get("documents") or []))
        if all(stored.get(rid) == document for rid, document in zip(ids, documents)):
            return {}
        found = await read(ids=ids, include=["embeddings"])
    except Exception as exc:
        logger.warning("record presence check failed, re-indexing: %s", exc)
        return None
    vectors = found.get("embeddings")  # an array: never test its truth value
    if vectors is None:
        return {"documents": documents}
    by_id = dict(zip(found["ids"], vectors))
    return {"documents": documents, "embeddings": [by_id[rid] for rid in ids]}
