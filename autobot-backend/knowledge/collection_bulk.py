# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Collection export and bulk delete for the knowledge base (Issue #412).

Split out of ``knowledge/collections.py`` (#22577) so that module stays under its size ceiling. The mixin is a base
of ``CollectionsMixin``, so these methods stay reachable on the knowledge base.
"""

import json
from typing import Any, Dict

from autobot_shared.fact_key_families import FACT_COLLECTIONS_PREFIX
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value
from knowledge.fact_aggregate import invalidates_fact_rows
from knowledge.fact_delete import FACT_NOT_FOUND

logger = get_logger(__name__)

NOT_FOUND = "not_found"  # stable marker of the not-found answer: callers match it, not the text (#21383)


def _not_found(collection_id: str) -> Dict[str, Any]:
    return {"success": False, "code": NOT_FOUND, "message": f"Collection not found: {collection_id}"}


def _unapproved(approved: dict | None, collection: Dict[str, Any], found: int, deletes_facts: bool = True):
    """The refusal of a delete that is not the approved one (#21383): another collection, or more facts; else None."""
    if approved is None:
        return None
    if collection.get("created_at") != approved.get("created_at"):
        return {"success": False, "message": "the collection changed since it was approved; nothing deleted"}
    if deletes_facts and found > (approved.get("facts") or 0):
        return {"success": False, "message": f"{found} facts exceed the approved count; nothing deleted"}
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

    @invalidates_fact_rows
    async def _delete_fact_completely(self, fid: str) -> None:
        """Delete a fact (vector, row, mappings) and take it out of every collection (Issue #398, #21945).

        Raises when the fact was not deleted: its memberships stay, so it is still listed and a retry finds it.
        """
        fid = decode_redis_value(fid)
        result = await self.delete_fact(fid)
        if result.get("status") != "success" and result.get("message") != FACT_NOT_FOUND:
            raise RuntimeError(f"fact {fid} was not deleted: {result.get('message')}")
        for cid in await self.redis().smembers(f"{FACT_COLLECTIONS_PREFIX}{fid}"):
            await self.redis().srem(f"collection:facts:{decode_redis_value(cid)}", fid)
        await self.redis().delete(f"{FACT_COLLECTIONS_PREFIX}{fid}")
