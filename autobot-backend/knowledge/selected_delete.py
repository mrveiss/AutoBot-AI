# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Delete exactly the facts a human selected, whatever collections they belong to (#21886, #17038).

Most facts belong to no collection (upload and ingest never write membership), so the selection is by fact id and
not by collection. The selected facts are deleted first (row, vectors, mappings: ``bulk_delete`` over ``delete_fact``,
which also invalidates the retrieval caches), and only a fact that is gone is then unlinked from every collection it
was in, as ``_delete_fact_completely`` does: one that was not deleted keeps its collections. ``approved`` {facts,
created_at} is checked with the same ``_unapproved`` the collection deletes use; there is no collection identity
here, so ``created_at`` is absent on both sides.

The preview also answers ``marks`` (a keyed digest of each existing fact's id and text) and ``summary`` (counts by
category and owner, and the oldest and newest creation date). The proposal keeps both, and no text or title: the
approval record outlives the deletion. A delete whose ``approved`` carries ``marks`` refuses, deleting nothing, when a
fact's text is not the one that was marked (#24003).
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime
from typing import Any, Dict, List, Tuple

from autobot_shared.fact_key_families import FACT_COLLECTIONS_PREFIX
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value
from knowledge.collection_bulk import _unapproved
from knowledge.fact_delete import CLEANUP_FAILED_AFTER_ROW, FACT_NOT_FOUND

logger = get_logger(__name__)

#: A selected fact as read for the delete: its text and its metadata.
_Read = Tuple[str, Dict[str, Any]]
#: The name the text digests are made under.
_MARKED_AS = "kb_documents_delete"
#: How much of a category name the approver is shown.
CATEGORY_CHARS = 40


def _mark(fact_id: str, content: str) -> str:
    """The server's keyed digest that binds a person's yes to what was there: it confirms no guess at the text."""
    from services.ai_line_enforcement import shown_call_fingerprint  # deferred: not loaded with the knowledge base

    return shown_call_fingerprint(_MARKED_AS, {"id": fact_id, "content": content})


def _marks(existing: Dict[str, _Read]) -> Dict[str, str]:
    return {fid: _mark(fid, content) for fid, (content, _) in existing.items()}


def _created_on(metadata: Dict[str, Any]) -> str | None:
    """The day in ``timestamp``, set when the fact is stored; None when it is missing or unreadable."""
    try:
        return datetime.fromisoformat(str(metadata["timestamp"])).date().isoformat()
    except (KeyError, ValueError):
        return None


def _category_name(value: Any) -> str:
    """Free text typed by people: one line, no control or format characters, no double quote, cut short."""
    text = "".join(c for c in " ".join(str(value or "").split()) if c.isprintable()).replace('"', "'")
    return text if len(text) <= CATEGORY_CHARS else f"{text[:CATEGORY_CHARS]}..."


def _summary(existing: Dict[str, _Read]) -> Dict[str, Any]:
    """What can be judged without content, from the ``category``, ``owner_id``/``user_id`` and ``timestamp`` fields.

    An empty key in ``categories`` or ``owners`` counts the facts that record none.
    """
    metadata = [meta for _, meta in existing.values()]
    days = sorted(day for meta in metadata if (day := _created_on(meta)))
    return {
        "categories": dict(Counter(_category_name(m.get("category")) for m in metadata)),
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

    async def _unlink_gone(self, fact_ids: List[str]) -> List[str]:
        """Take facts that are gone out of their collections; returns those where it failed. Each one is tried."""
        unclean: List[str] = []
        for fid in fact_ids:
            try:
                await self._unlink_from_collections(fid)
            except Exception as exc:
                logger.error("Fact %s is deleted but was not taken out of its collections: %s", fid, exc)
                unclean.append(fid)
        return unclean

    async def _delete_each(self, existing: List[str], gone: List[str]) -> Tuple[List[str], List[str], List[str]]:
        """``bulk_delete`` first, then unlink what is gone: ``(deleted, not deleted, clean-up not complete)``.

        A fact that was already gone (*gone*, or by the time of its delete) counts as done and is unlinked too.
        """
        result = await self.bulk_delete(existing) if existing else {"errors": []}
        if "errors" not in result:  # an error answer names nothing: none is known to be gone, and some may be
            self._schedule_bm25_refresh()
        reasons = result.get("reasons", {})
        not_done = set(result.get("errors", existing))
        already = {fid for fid in not_done if reasons.get(fid) == FACT_NOT_FOUND}
        partly = {fid for fid in not_done if reasons.get(fid) == CLEANUP_FAILED_AFTER_ROW}
        deleted = [fid for fid in existing if fid not in not_done or fid in partly]
        unclean = partly | set(await self._unlink_gone([*deleted, *sorted(already), *gone]))
        return deleted, sorted(not_done - already - partly), sorted(unclean)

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
            deleted, failed, unclean = await self._delete_each(list(existing), sorted(set(fact_ids) - set(existing)))
            logger.info("Deleted %d of %d selected facts", len(deleted), len(existing))
            return self._selected_outcome(len(deleted), len(existing), failed, unclean)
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
    def _selected_outcome(deleted: int, wanted: int, failed: List[str], unclean: List[str]) -> Dict[str, Any]:
        outcome = {"success": not failed, "deleted_count": deleted, "errors": failed, "unclean": unclean}
        if failed:
            return {**outcome, "message": f"only {deleted} of {wanted} facts deleted"}
        return {**outcome, "message": f"Deleted {deleted} facts"}
