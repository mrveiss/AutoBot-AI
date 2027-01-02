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

import json
from typing import Any, Dict, Optional

from autobot_shared.logging_manager import get_logger
from knowledge.ownership_index import OWNER_KEYS, OWNERSHIP_KEYS
from knowledge.quarantine import RESEARCH_QUARANTINE_FILTER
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
#: again is, since that deletes every row naming the fact and writes one new row (``delete_fact_vector``).
_STALE_MESSAGE = (
    "The change is saved, but search may still apply the previous access. Send it again. "
    "If this message comes back, save the text of the fact again: that rebuilds its search entry."
)


def stale_access(written: bool, fact_id: str, update: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """``update_fact``'s error when *update* sets what search filters on and the vector rows were not *written*.

    Any such field sent counts, changed or not, so a resend that fails says so too. ``search_stale`` marks
    this result: its message is fixed text a route may show.
    """
    if written or SEARCH_FILTER_KEYS.isdisjoint(update):
        return None
    return {"status": "error", "message": _STALE_MESSAGE, "fact_id": fact_id, "search_stale": True}


#: Said with ``search_stale`` when a change is saved and what search reads could not be brought up to date.
SEARCH_BEHIND = "Saved; search has not been updated yet."


def saved_but_behind(fact_id: str, update: Dict[str, Any]) -> Dict[str, Any]:
    """``update_fact``'s answer when a step after the save failed: :func:`stale_access`'s, where access was sent."""
    behind = {"status": "error", "message": SEARCH_BEHIND, "fact_id": fact_id, "search_stale": True}
    return stale_access(False, fact_id, update) or behind


def _done_but_behind(fact_id: str, update: Dict[str, Any]) -> Dict[str, Any]:
    """The update is done and a vector write did not take: ``success`` with ``search_stale``, :func:`stale_access`'s
    error instead where access was sent."""
    done = {"status": "success", "fact_id": fact_id, "action": "updated"}
    return stale_access(False, fact_id, update) or {**done, "search_stale": True, "message": SEARCH_BEHIND}


async def carry_update_to_vectors(
    kb: Any, fact_id: str, content: Optional[str], metadata: Dict[str, Any], update: Optional[Dict[str, Any]]
) -> Optional[Dict[str, Any]]:
    """Write a fact's update to its vector rows; the answer that says so if search is left behind, else ``None``.

    *content* is the new text (``None``: unchanged, so nothing is re-embedded), *metadata* the fact's whole
    metadata after the merge, *update* what the caller sent. A new text whose vector was not written is a success
    that says ``search_stale``: the text is stored, and search does not find it yet.
    """
    unfound = {"status": "success", "fact_id": fact_id, "action": "updated", "search_stale": True}
    if not kb.vector_store:
        return None if content is None else unfound
    if content is not None:
        try:
            # False: the old vector is gone and no new one was written (#24336)
            return None if await kb._revectorize_fact(fact_id, content, metadata) else unfound
        except Exception:
            if stale := stale_access(False, fact_id, update or {}):
                logger.warning("Fact %s could not be re-vectorized; search is left behind", fact_id, exc_info=True)
                return stale
            raise
    if update is None:
        return None
    # #12623: content unchanged, metadata changed -- a filtered search only sees it on the rows.
    written = await kb._sync_fact_metadata_in_chromadb(fact_id, metadata)
    return _done_but_behind(fact_id, update) if written is False else None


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
