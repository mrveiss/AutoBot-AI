# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Collection export and bulk delete for the knowledge base (Issue #412).

Split out of ``knowledge/collections.py`` (#22577) so that module stays under its size ceiling. The mixin is a base
of ``CollectionsMixin``, so these methods stay reachable on the knowledge base.
"""

import json
from collections.abc import Mapping
from typing import Any, Dict, List

from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value

logger = get_logger(__name__)

NOT_FOUND = "not_found"  # stable marker of the not-found answer: callers match it, not the text (#21383)


def _not_found(collection_id: str) -> Dict[str, Any]:
    return {"success": False, "code": NOT_FOUND, "message": f"Collection not found: {collection_id}"}


def _unapproved(approved: dict | None, collection: Dict[str, Any], deletes_facts: bool) -> Dict[str, Any] | None:
    """The refusal of a delete that is not the approved one (#21383), else None.

    *approved* carries ``created_at``, the identity of the collection, and ``listed``, the facts that may go.
    """
    if deletes_facts and not isinstance((approved or {}).get("listed"), Mapping):
        return {"success": False, "message": "no approved list of facts; nothing deleted"}
    if approved is not None and collection.get("created_at") != approved.get("created_at"):
        return {"success": False, "message": "the collection changed since it was approved; nothing deleted"}
    return None


class CollectionBulkMixin:
    """Export a collection and bulk-delete its facts."""

    # =========================================================================
    # COLLECTION BULK OPERATIONS (Issue #412)
    # =========================================================================

    async def _export_single_fact(
        self,
        fid: str,
        include_content: bool,
        include_metadata: bool,
    ) -> Dict[str, Any] | None:
        """Export a single fact with optional content/metadata (Issue #398: extracted)."""
        fact_data = await self.redis().hgetall(f"fact:{fid}")
        if not fact_data:
            return None

        decoded = {}
        for k, v in fact_data.items():
            key = decode_redis_value(k)
            val = decode_redis_value(v)
            decoded[key] = val

        export_fact: Dict[str, Any] = {"id": fid}

        if include_content:
            export_fact["content"] = decoded.get("content", "")

        if include_metadata:
            export_fact["category"] = decoded.get("category", "")
            export_fact["created_at"] = decoded.get("created_at", "")
            export_fact["updated_at"] = decoded.get("updated_at", "")
            if "metadata" in decoded:
                try:
                    export_fact["metadata"] = json.loads(decoded["metadata"])
                except Exception:
                    export_fact["metadata"] = {}

        return export_fact

    async def _get_bulk_delete_preview(self, collection_id: str) -> Dict[str, Any]:
        """Get preview of bulk delete operation (Issue #398: extracted)."""
        collection = await self._get_collection_data(collection_id)
        if not collection:
            return _not_found(collection_id)

        fact_count = await self.redis().scard(f"collection:facts:{collection_id}")
        return {
            "success": True,
            "collection_id": collection_id,
            "facts_to_delete": fact_count,
            "confirm_required": True,
            "message": f"Set confirm=True to delete {fact_count} facts",
        }

    async def _collection_members(self, collection_id: str) -> List[str]:
        """The ids the collection lists, sorted; some may belong to facts that are gone."""
        return sorted(decode_redis_value(m) for m in await self.redis().smembers(f"collection:facts:{collection_id}"))

    async def collection_fact_fingerprints(self, collection_id: str) -> Dict[str, str]:
        """The facts in the collection that exist now, each with its fingerprint, for a proposal to list."""
        return await self.fact_fingerprints(await self._collection_members(collection_id))

    async def _delete_listed_members(self, collection_id: str, listed: Mapping[str, str]) -> Dict[str, Any]:
        """Delete the listed facts that are still in the collection; ``facts_staying`` is how many it then holds.

        A listed fact that left the collection is not deleted, and one that joined it since is not touched. An id
        whose fact is gone is taken off the list, so it does not keep the collection.
        """
        members = await self._collection_members(collection_id)
        result = await self.delete_selected_facts({fid: listed[fid] for fid in members if fid in listed})
        result["left_ids"] = [*result["left_ids"], *(fid for fid in listed if fid not in set(members))]
        try:
            gone, unfinished = await self._unlink_gone(members)
            if gone:
                await self.redis().srem(f"collection:facts:{collection_id}", *gone)
            staying = await self._update_collection_fact_count(collection_id)
        except Exception as exc:  # the ids just deleted must still be reported, and the collection stays
            logger.error("Collection %s was not settled after a delete: %s", collection_id, type(exc).__name__)
            unfinished, staying = members, len(members)
        return {**result, "not_unlinked_ids": unfinished, "facts_staying": staying}
