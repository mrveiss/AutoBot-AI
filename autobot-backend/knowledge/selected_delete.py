# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Delete exactly the facts a human selected, whatever collections they belong to (#21886, #17038).

Most facts belong to no collection (upload and ingest never write membership), so the selection is by fact id and
not by collection. Each existing selected fact is unlinked from every collection it is in, then deleted completely (row,
vectors, mappings, through ``delete_fact``, which also invalidates the retrieval caches). ``approved`` {facts,
created_at} is checked with the same ``_unapproved`` the collection deletes use; there is no collection identity
here, so ``created_at`` is absent on both sides.

The preview also answers ``marks`` (a digest of each existing fact's id and text) and ``summary`` (counts by
category and owner, and the oldest and newest creation date). The proposal keeps both, and no text or title: the
approval record outlives the deletion. A delete whose ``approved`` carries ``marks`` refuses, deleting nothing, when a
fact's text is not the one that was marked (#24003).
The deletion itself is the knowledge base's ``bulk_delete``.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from datetime import datetime
from typing import Any, Dict, List, Tuple

from autobot_shared.fact_key_families import FACT_COLLECTIONS_PREFIX
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value
from knowledge.collection_bulk import _unapproved

logger = get_logger(__name__)

#: A selected fact as read for the delete: its text and its metadata.
_Read = Tuple[str, Dict[str, Any]]


def _mark(fact_id: str, content: str) -> str:
    """The id is hashed with the text, so equal texts do not show as equal digests."""
    return hashlib.sha256(f"{fact_id}\x00{content}".encode("utf-8")).hexdigest()


def _marks(existing: Dict[str, _Read]) -> Dict[str, str]:
    return {fid: _mark(fid, content) for fid, (content, _) in existing.items()}


def _created_on(metadata: Dict[str, Any]) -> str | None:
    """The day in ``timestamp``, set when the fact is stored; None when it is missing or unreadable."""
    try:
        return datetime.fromisoformat(str(metadata["timestamp"])).date().isoformat()
    except (KeyError, ValueError):
        return None


def _summary(existing: Dict[str, _Read]) -> Dict[str, Any]:
    """What can be judged without content, from the ``category``, ``owner_id``/``user_id`` and ``timestamp`` fields.

    An empty key in ``categories`` or ``owners`` counts the facts that record none.
    """
    metadata = [meta for _, meta in existing.values()]
    days = sorted(day for meta in metadata if (day := _created_on(meta)))
    return {
        "categories": dict(Counter(" ".join(str(m.get("category") or "").split()) for m in metadata)),
        "owners": dict(Counter(str(m.get("owner_id") or m.get("user_id") or "") for m in metadata)),
        "oldest": days[0] if days else None,
        "newest": days[-1] if days else None,
        "undated": len(metadata) - len(days),
    }


def changed_since(marks: Dict[str, str], approved_marks: Dict[str, str] | None) -> List[str]:
    """The ids whose text is not the approved one; one the approver saw no mark for counts as changed."""
    return sorted(fid for fid, mark in marks.items() if (approved_marks or {}).get(fid) != mark)


class SelectedFactsDeleteMixin:
    """The selected-facts delete of the knowledge base (membership-agnostic)."""

    async def _existing_selected(self, fact_ids: List[str]) -> Dict[str, _Read]:
        """The selected ids that exist now (de-duplicated, sorted), each with its text and metadata.

        Existence is settled the way ``delete_fact`` settles it: the Redis hash is only a projection, so a fact
        whose hash is missing but whose durable row exists still counts (and is deleted).
        """
        found: Dict[str, _Read] = {}
        for fid in sorted(set(fact_ids)):
            if (current := await self._read_fact_for_write(fid)) is not None:
                found[fid] = (str(current[0].get("content") or ""), current[1])
        return found

    async def _unlink_from_collections(self, fid: str) -> None:
        """Take the fact out of every collection it is in and refresh their counts. Idempotent; the row is untouched."""
        collections = [decode_redis_value(c) for c in await self.redis().smembers(f"{FACT_COLLECTIONS_PREFIX}{fid}")]
        for cid in collections:
            await self.redis().srem(f"collection:facts:{cid}", fid)
        for cid in collections:
            await self._update_collection_fact_count(cid)
        await self.redis().delete(
            f"{FACT_COLLECTIONS_PREFIX}{fid}"
        )  # last: until it is gone a retry redoes the whole unlink

    async def _unlink_each(self, existing: List[str]) -> List[str]:
        """Take each fact out of its collections; returns those done. It stops at the first failure.

        The unlink comes first and is idempotent while the durable row exists, so a failure leaves facts a retry
        still finds and finishes; after the delete there is nothing left to repair.
        """
        unlinked: List[str] = []
        try:
            for fid in existing:
                await self._unlink_from_collections(fid)
                unlinked.append(fid)
        except Exception as exc:
            logger.error("Unlinking stopped after %d of %d selected facts: %s", len(unlinked), len(existing), exc)
        return unlinked

    async def _delete_each(self, existing: List[str]) -> List[str]:
        """Unlink, then ``bulk_delete`` what was unlinked; returns the ids that were deleted."""
        unlinked = await self._unlink_each(existing)
        if not unlinked:
            return []
        result = await self.bulk_delete(unlinked)
        failed = set(result.get("errors", unlinked))  # an error answer has no list: none is known to be gone
        return [fid for fid in unlinked if fid not in failed]

    @staticmethod
    def _selected_preview(existing: Dict[str, _Read]) -> Dict[str, Any]:
        return {
            "success": True,
            "facts_to_delete": len(existing),
            "confirm_required": True,
            "marks": _marks(existing),
            "summary": _summary(existing),
        }

    async def delete_selected_facts(
        self, fact_ids: List[str], confirm: bool = False, approved: dict | None = None
    ) -> Dict[str, Any]:
        """Delete the selected facts that exist; without ``confirm`` only describe them (read only)."""
        try:
            existing = await self._existing_selected(fact_ids)
            if not confirm:
                return self._selected_preview(existing)
            if refused := self._unapproved_selection(approved, existing):
                return refused
            done = await self._delete_each(list(existing))
            logger.info("Deleted %d of %d selected facts", len(done), len(existing))
            return self._selected_outcome(done, list(existing))
        except Exception as e:
            logger.error("Failed to delete the selected facts: %s", e)
            return {"success": False, "message": "Knowledge operation failed"}

    @staticmethod
    def _unapproved_selection(approved: dict | None, existing: Dict[str, _Read]) -> Dict[str, Any] | None:
        """The refusal of a delete that is not the approved one: more facts, or a changed text; else None."""
        if refused := _unapproved(approved, {}, len(existing)):
            return refused
        if approved is None or "marks" not in approved:
            return None
        if changed := changed_since(_marks(existing), approved["marks"]):
            return {"success": False, "message": f"{len(changed)} facts changed since approval; nothing deleted"}
        return None

    @staticmethod
    def _selected_outcome(deleted: List[str], wanted: List[str]) -> Dict[str, Any]:
        gone = set(deleted)
        failed = [fid for fid in wanted if fid not in gone]
        outcome = {"success": not failed, "deleted_count": len(deleted), "errors": failed}
        if failed:
            return {**outcome, "message": f"only {len(deleted)} of {len(wanted)} facts deleted"}
        return {**outcome, "message": f"Deleted {len(deleted)} facts"}
