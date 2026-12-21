# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Category path search for the knowledge base (Issue #398, #411).

Split out of ``knowledge/categories.py`` (#22577) so that module stays under its size ceiling. The mixin is a base
of ``CategoriesMixin``, so ``search_categories_by_path`` and its helpers stay reachable on the knowledge base.
"""

from typing import Any, Dict, List

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


class CategorySearchMixin:
    """Search categories by path pattern over the Redis ``category:path:*`` keys."""

    def _build_redis_path_pattern(self, path_pattern: str) -> str:
        """Build Redis SCAN pattern from path pattern (Issue #398: extracted)."""
        pattern = path_pattern.strip().lower()
        if pattern.endswith("*"):
            return f"category:path:{pattern}"
        return f"category:path:{pattern}*"

    async def _collect_matching_keys(self, redis_pattern: str, max_keys: int) -> List[str]:
        """Collect Redis keys matching pattern. Issue #620.

        Args:
            redis_pattern: Redis key pattern to match
            max_keys: Maximum number of keys to collect

        Returns:
            List of matching key strings
        """
        keys = []
        async for key in self.redis().scan_iter(match=redis_pattern, count=100):
            key = key.decode("utf-8") if isinstance(key, bytes) else key
            keys.append(key)
            if len(keys) >= max_keys:
                break
        return keys

    async def _batch_fetch_category_data(self, category_ids: List[str], limit: int) -> List[Dict[str, Any]]:
        """Batch fetch and decode category data. Issue #620.

        Args:
            category_ids: List of category IDs to fetch
            limit: Maximum number of results

        Returns:
            List of decoded category data dicts
        """
        pipe = self.redis().pipeline()
        for cat_id in category_ids:
            pipe.hgetall(f"category:{cat_id}")
        results = await pipe.execute()

        matching = []
        for result in results:
            if result:
                cat_data = self._decode_category_data(result)
                if cat_data:
                    matching.append(cat_data)
            if len(matching) >= limit:
                break
        return matching

    async def _scan_matching_categories(self, redis_pattern: str, limit: int) -> List[Dict[str, Any]]:
        """Scan Redis for categories matching pattern (Issue #398: extracted)."""
        keys = await self._collect_matching_keys(redis_pattern, limit * 2)
        if not keys:
            return []

        pipe = self.redis().pipeline()
        for key in keys:
            pipe.get(key)
        category_ids = await pipe.execute()

        valid_ids = []
        for cat_id in category_ids:
            if cat_id:
                cat_id = cat_id.decode("utf-8") if isinstance(cat_id, bytes) else cat_id
                valid_ids.append(cat_id)
            if len(valid_ids) >= limit:
                break

        if not valid_ids:
            return []

        matching = await self._batch_fetch_category_data(valid_ids, limit)
        matching.sort(key=lambda x: x.get("path", ""))
        return matching

    def _decode_category_data(self, data: dict) -> Dict[str, Any] | None:
        """Decode category data from Redis hash (helper for batched operations)."""
        if not data:
            return None
        result = {}
        for k, v in data.items():
            key = k.decode("utf-8") if isinstance(k, bytes) else k
            val = v.decode("utf-8") if isinstance(v, bytes) else v
            if key in ("fact_count",):
                try:
                    val = int(val)
                except ValueError:
                    pass
            result[key] = val
        return result

    async def search_categories_by_path(self, path_pattern: str, limit: int = 50) -> Dict[str, Any]:
        """Search categories by path pattern (Issue #398: refactored)."""
        if not self._aioredis_client:
            return {"success": False, "message": "Redis not available"}

        try:
            redis_pattern = self._build_redis_path_pattern(path_pattern)
            matching_categories = await self._scan_matching_categories(redis_pattern, limit)

            return {
                "success": True,
                "pattern": path_pattern,
                "categories": matching_categories,
                "count": len(matching_categories),
            }
        except Exception as e:
            logger.error("Failed to search categories by path '%s': %s", path_pattern, e)
            return {"success": False, "message": "Category operation failed"}
