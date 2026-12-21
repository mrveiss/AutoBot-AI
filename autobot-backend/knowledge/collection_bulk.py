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
from autobot_shared.time_utils import now_utc
from knowledge.fact_aggregate import invalidates_fact_rows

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
            key = k.decode("utf-8") if isinstance(k, bytes) else k
            val = v.decode("utf-8") if isinstance(v, bytes) else v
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

    async def export_collection(
        self,
        collection_id: str,
        include_content: bool = True,
        include_metadata: bool = True,
    ) -> Dict[str, Any]:
        """Export all facts in a collection (Issue #398: refactored)."""
        if not self._aioredis_client:
            return {"success": False, "message": "Redis not available"}

        try:
            collection = await self._get_collection_data(collection_id)
            if not collection:
                return _not_found(collection_id)

            fact_ids = await self.redis().smembers(f"collection:facts:{collection_id}")

            facts = []
            for fid in fact_ids:
                if isinstance(fid, bytes):
                    fid = fid.decode("utf-8")
                export_fact = await self._export_single_fact(fid, include_content, include_metadata)
                if export_fact:
                    facts.append(export_fact)

            return {
                "success": True,
                "collection": {
                    "id": collection.get("id"),
                    "name": collection.get("name"),
                    "description": collection.get("description"),
                },
                "facts": facts,
                "total_count": len(facts),
                "exported_at": now_utc().isoformat(),
            }

        except Exception as e:
            logger.error("Failed to export collection '%s': %s", collection_id, e)
            return {"success": False, "message": "Collection operation failed"}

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
        """Delete a fact and remove from all collections (Issue #398: extracted)."""
        fid = fid.decode("utf-8") if isinstance(fid, bytes) else fid
        collections = await self.redis().smembers(f"{FACT_COLLECTIONS_PREFIX}{fid}")
        for cid in collections:
            cid = cid.decode("utf-8") if isinstance(cid, bytes) else cid
            await self.redis().srem(f"collection:facts:{cid}", fid)
        await self.redis().delete(f"fact:{fid}")
        await self.redis().delete(f"{FACT_COLLECTIONS_PREFIX}{fid}")

    async def bulk_delete_collection_facts(
        self, collection_id: str, confirm: bool = False, approved: dict | None = None
    ) -> Dict[str, Any]:
        """Delete all facts in a collection (Issue #398); ``approved`` {facts, created_at} (#21383) refuses others."""
        if not self._aioredis_client:
            return {"success": False, "message": "Redis not available"}

        if not confirm:
            return await self._get_bulk_delete_preview(collection_id)

        try:
            collection = await self._get_collection_data(collection_id)
            if not collection:
                return _not_found(collection_id)

            fact_ids = await self.redis().smembers(f"collection:facts:{collection_id}")
            if refused := _unapproved(approved, collection, len(fact_ids)):
                return refused
            deleted_count = 0
            for fid in fact_ids:
                await self._delete_fact_completely(fid)
                deleted_count += 1

            await self.redis().hset(f"collection:{collection_id}", "fact_count", 0)
            logger.info(
                "Bulk deleted %d facts from collection '%s'",
                deleted_count,
                collection_id,
            )

            return {
                "success": True,
                "collection_id": collection_id,
                "deleted_count": deleted_count,
                "message": f"Deleted {deleted_count} facts from collection",
            }

        except Exception as e:
            logger.error("Failed to bulk delete facts in collection '%s': %s", collection_id, e)
            return {"success": False, "message": "Collection operation failed"}
