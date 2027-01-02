# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A fact's metadata change, written to the vector rows that are provably that fact's (#12623, #16654).

A row is the fact's when it is keyed by the fact id, or carries it as ``fact_id``, which the fact write path
sets itself. ``document_id``, ``doc_id`` and ``ref_doc_id`` are no proof: the other chunks of a document carry
chunk 0's fact id there, and ``document_id`` can come from a caller. A row that only names the fact in one of
those is left alone and counted in the log. A row written through llama-index carries a second copy of its
metadata in ``_node_content``, which is what a node read back through llama-index shows; both are updated.
"""

import asyncio
import json
from typing import Any, Dict, List, Optional

from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure
from knowledge.long_fact_embedding import window_metadata
from knowledge.ownership_index import OWNER_KEYS, OWNERSHIP_KEYS
from knowledge.quarantine import RESEARCH_QUARANTINE_FILTER
from knowledge.reindex_source import CONTEXT_GROUP_FIELD, GROUP_FIELDS, context_group
from knowledge.serving import VALIDITY_END_FIELDS, VALIDITY_START_FIELD
from knowledge.vector_repair import FACT_ID_METADATA_KEYS
from utils.chroma_paging import METADATA_PAGE_SIZE, iter_collection_pages_sync

logger = get_logger(__name__)

_NODE_CONTENT = "_node_content"

#: Fields a search decides on from a vector row: who reads it, the store-side grounding filter's keys
#: (collection, trust state, superseded mark) and the validity window the serving check reads off the hit.
SEARCH_FILTER_KEYS = frozenset(
    {*OWNERSHIP_KEYS, *OWNER_KEYS, *VALIDITY_END_FIELDS, VALIDITY_START_FIELD, "is_active"}
    | {key for clause in RESEARCH_QUARANTINE_FILTER["$and"] for key in clause}
)

#: A failed write is cured by a resend. A row that cannot be shown to be the fact's is not: saving the fact's text
#: again is, since that deletes the fact's rows, also those that only name it, and writes one new row
#: (``delete_fact_vector``).
_STALE_MESSAGE = (
    "The change is saved, but search may not be up to date with it. Send it again. "
    "If this message comes back, save the text of the fact again: that rebuilds its search entry."
)

#: What a saved change says when its vector was not written.
_UNFOUND_MESSAGE = "Saved, but search cannot find this entry yet. If that does not change, save the entry's text again."

#: ``content_to_embed``'s answer when the rows could not be read: whether a context is outdated is not known.
UNREAD_ROWS = object()

#: ``_revectorize_fact``'s answer when no new vector was made and the old rows stay.
ROWS_KEPT = object()


def stale_access(
    written: bool, fact_id: str, update: Dict[str, Any], watched: frozenset = SEARCH_FILTER_KEYS
) -> Optional[Dict[str, Any]]:
    """``update_fact``'s error when *update* sets a *watched* field and the vector rows were not *written*.

    Any such field sent counts, changed or not, so a resend that fails says so too. ``search_stale`` marks
    this result: its message is fixed text a route may show.
    """
    if written or watched.isdisjoint(update):
        return None
    return {"status": "error", "message": _STALE_MESSAGE, "fact_id": fact_id, "search_stale": True}


def context_outdated(row: Dict[str, Any], current: Dict[str, Any]) -> bool:
    """Whether a vector row holds a context that was not written for *current*'s document and readers (#23802).

    A reindex writes the context of a document's chunk from the chunks in the same group, and records the group
    on the row. The record stays until the row is replaced, so an update sent again after a failed embedding
    still finds it. A row without a context is never outdated.
    """
    return bool(row.get("has_context")) and row.get(CONTEXT_GROUP_FIELD) != context_group(current)


def _holds_outdated_context(collection: Any, fact_id: str, current: Dict[str, Any]) -> bool:
    rows = _rows_where(collection, {"fact_id": fact_id})
    rows.update(_rows(collection.get(ids=[fact_id], include=["metadatas"])))
    return any(context_outdated(row or {}, current) for row in rows.values())


def holds_only_text(collection: Any, fact_id: str, text: str) -> bool:
    """Whether the fact has rows and every one of them holds *text*; ``False`` when they cannot be read.

    ``False`` removes them: a lost vector is made again by the reconciler, an old text left in search is not.
    """
    try:
        pages = iter_collection_pages_sync(
            collection.get, page_size=METADATA_PAGE_SIZE, where={"fact_id": fact_id}, include=["documents"]
        )
        found = [*pages, collection.get(ids=[fact_id], include=["documents"])]
    except Exception as exc:
        logger.warning("Fact %s: its vector rows could not be read: %s", fact_id, describe_failure(exc))
        return False
    documents = [document for page in found for document in page.get("documents") or []]
    return bool(documents) and all(document == text for document in documents)


def other_rows_of(collection: Any, fact_id: str) -> List[str]:
    """Ids of the fact's rows other than the one under its id: what may be removed as the fact's.

    A row with another ``fact_id`` is left even when its ``document_id`` is this fact: chunk 0's fact id is the
    document id, which the other chunks carry there.
    """
    rows = _rows_where(collection, {"$or": [{"fact_id": fact_id}, {"document_id": fact_id}]})
    return [i for i, row in rows.items() if i != fact_id and (row or {}).get("fact_id") in (None, "", fact_id)]


def _other_rows(collection: Any, fact_id: str) -> Optional[List[str]]:
    """:func:`other_rows_of`, or ``None`` without a row under the fact's own id."""
    if fact_id not in _rows(collection.get(ids=[fact_id], include=["metadatas"])):
        return None
    return other_rows_of(collection, fact_id)


async def refresh_row(
    kb: Any, collection: Any, fact_id: str, text: str, embedding: List[float], metadata: Dict[str, Any]
) -> Any:
    """Give the row under the fact id its new vector in place; ``None`` when there is none.

    The metadata goes first, and ``has_context`` is cleared only in the write that brings the vector, so after a
    failure (``ROWS_KEPT``) the row still says its context is outdated.
    """
    others = await asyncio.to_thread(_other_rows, collection, fact_id)
    if others is None:
        return None
    if others:
        await asyncio.to_thread(collection.delete, ids=others)
    marks = {"has_context": False, **window_metadata(text)}
    if await kb._sync_fact_metadata_in_chromadb(fact_id, metadata):
        try:
            await asyncio.to_thread(collection.update, ids=[fact_id], embeddings=[embedding], metadatas=[marks])
            return True
        except Exception as exc:
            logger.warning("Fact %s: its vector could not be replaced: %s", fact_id, describe_failure(exc))
    await kb._record_failed_vectorization(fact_id, "the vector row could not be updated (re-vectorize)")
    return ROWS_KEPT


async def _answer_for_kept_rows(
    kb: Any, fact_id: str, metadata: Dict[str, Any], update: Dict[str, Any]
) -> Dict[str, Any]:
    """The old rows get *metadata* now and keep their ``context_group``, so a resend embeds again."""
    written = await kb._sync_fact_metadata_in_chromadb(fact_id, metadata)
    behind = {"status": "success", "fact_id": fact_id, "action": "updated", "search_stale": True}
    return stale_access(written, fact_id, update) or {**behind, "message": _STALE_MESSAGE}


async def content_to_embed(
    kb: Any, fact_id: str, submitted: Optional[str], stored: str, current: Dict[str, Any]
) -> Any:
    """The text an update has to embed: *stored* for a new text or an outdated context, else ``None``.

    Rows that cannot be read give :data:`UNREAD_ROWS`. Each row keeps the record of its group, so the same
    update sent again finds an outdated context.
    """
    if submitted is not None:
        return stored
    if not kb.vector_store:
        return None
    try:
        outdated = await asyncio.to_thread(_holds_outdated_context, kb.vector_store._collection, fact_id, current)
    except Exception as exc:
        logger.warning("Fact %s: its vector rows could not be read: %s", fact_id, describe_failure(exc))
        return UNREAD_ROWS
    return stored if outdated else None


async def carry_update_to_vectors(
    kb: Any, fact_id: str, content: Any, metadata: Dict[str, Any], update: Optional[Dict[str, Any]]
) -> Optional[Dict[str, Any]]:
    """Write a fact's update to its vector rows; the :func:`stale_access` error if search is left behind.

    *content* is :func:`content_to_embed`'s answer (``None``: neither the text nor its context changed, so nothing
    is re-embedded). With :data:`UNREAD_ROWS` the metadata is synced, and an update of who may read or of the
    group is answered as search being behind.
    *metadata* the fact's whole metadata after the merge, *update* what the caller sent. A text that had to be
    embedded and whose vector was not written is a success that says ``search_stale`` with a fixed ``message``:
    the text is stored, and search does not find it yet. When the rows with this same text stayed, their metadata
    is synced and search is answered as behind.
    """
    unfound = {"status": "success", "fact_id": fact_id, "action": "updated", "search_stale": True}
    unfound["message"] = _UNFOUND_MESSAGE
    if not kb.vector_store:
        return None if content is None else unfound
    watched = SEARCH_FILTER_KEYS
    if unread := content is UNREAD_ROWS:
        content, watched = None, SEARCH_FILTER_KEYS | GROUP_FIELDS
    if content is not None:
        try:
            written = await kb._revectorize_fact(fact_id, content, metadata)
            if written is ROWS_KEPT:
                return await _answer_for_kept_rows(kb, fact_id, metadata, update or {})
            return None if written else unfound
        except Exception:
            if stale := stale_access(False, fact_id, update or {}):
                logger.warning("Fact %s could not be re-vectorized; search is left behind", fact_id, exc_info=True)
                return stale
            raise
    if update is None:
        return None
    # #12623: content unchanged, metadata changed -- a filtered search only sees it on the rows.
    written = await kb._sync_fact_metadata_in_chromadb(fact_id, metadata)
    return stale_access(written and not unread, fact_id, update, watched)


def _with_node_copy(row: Dict[str, Any], changes: Dict[str, Any]) -> Dict[str, Any]:
    """*changes*, plus the row's node copy with the same changes when it has one that parses."""
    try:
        node = json.loads(row[_NODE_CONTENT])
        node["metadata"] = {**node["metadata"], **changes}
    except (KeyError, TypeError, ValueError):
        return dict(changes)
    return {**changes, _NODE_CONTENT: json.dumps(node, ensure_ascii=False)}


def _rows(found: Any) -> Dict[str, Any]:
    """``{row id: metadata}`` of a collection ``get``."""
    if not isinstance(found, dict):
        return {}
    return dict(zip(found.get("ids") or [], found.get("metadatas") or []))


def _rows_where(collection: Any, where: Dict[str, Any]) -> Dict[str, Any]:
    """Every row matching *where*, read to the end in pages, so a write after it cannot shift the read."""
    rows: Dict[str, Any] = {}
    for page in iter_collection_pages_sync(
        collection.get, page_size=METADATA_PAGE_SIZE, where=where, include=["metadatas"]
    ):
        rows.update(_rows(page))
    return rows


def update_fact_rows(collection: Any, fact_id: str, changes: Dict[str, Any]) -> bool:
    """Apply *changes* to each row of *fact_id*; with none found, address the row by the fact id.

    ``False`` when a row without a ``fact_id`` names it: that row was not written. It can stand beside a proven
    one, because an earlier background writer stored facts under fresh ids and the fact was then vectorized again.
    """
    # Only the write that brings a context's vector may set its group: set earlier, a resend would not embed.
    changes = {key: value for key, value in changes.items() if key != CONTEXT_GROUP_FIELD}
    by_id = _rows_where(collection, {"fact_id": fact_id})
    by_id.update(_rows(collection.get(ids=[fact_id], include=["metadatas"])))
    unproven = _log_unproven_rows(collection, fact_id, by_id)
    ids = list(by_id) or [fact_id]
    metadatas = [_with_node_copy(by_id.get(row_id) or {}, changes) for row_id in ids]
    collection.update(ids=ids, metadatas=metadatas)
    return not unproven


def _log_unproven_rows(collection: Any, fact_id: str, ours: Dict[str, Any]) -> int:
    """Count the rows that name *fact_id* only as a document reference and so were not written."""
    where = {"$or": [{key: fact_id} for key in FACT_ID_METADATA_KEYS if key != "fact_id"]}
    named = _rows_where(collection, where)
    left = [row_id for row_id, meta in named.items() if row_id not in ours and not (meta or {}).get("fact_id")]
    if left:
        logger.warning("Fact %s: %d row(s) with no fact_id name it as a document; left unchanged", fact_id, len(left))
    return len(left)
