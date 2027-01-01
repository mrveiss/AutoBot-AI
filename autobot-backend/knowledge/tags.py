# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Knowledge Base Tags Management Module

Contains the TagsMixin class for tag operations including adding,
removing, searching, and managing tags on facts.
"""

import asyncio
import functools
import json
from typing import TYPE_CHECKING, Any, Callable, Dict, List

if TYPE_CHECKING:
    import redis
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value
from knowledge.fact_claim import FactNotWritten, change_stored_metadata, refusal
from knowledge.fact_delete import FACT_NOT_FOUND
from knowledge.fact_stream import facts_page_by_id
from knowledge.search_components.helpers import matches_category
from knowledge.tag_style import TagStyleMixin

logger = get_logger(__name__)


class TagsMixin(TagStyleMixin):
    """
    Tag management mixin for knowledge base.

    Provides tag operations:
    - Add tags to facts
    - Remove tags from facts
    - Get fact tags
    - Search facts by tags
    - List all tags
    - Bulk tag operations

    Key Features:
    - Redis SET-based tag indexing
    - Fast tag lookups
    - Tag normalization
    """

    # Type hints for attributes from base class
    redis_client: "redis.Redis"

    def _normalize_tags(self, tags: List[str]) -> List[str]:
        """Normalize tags to lowercase and strip whitespace (Issue #398: extracted)."""
        return [t.lower().strip() for t in tags if t.strip()]

    async def _set_fact_tags(self, fact_id: str, change: Callable[[set], set]) -> tuple[List[str], List[str]]:
        """Write ``change(current tags)`` inside the claim; the tags after, and those added or removed."""
        after, differing = [], []

        def apply(metadata: dict) -> None:
            before = set(metadata.get("tags", []))
            new = change(before)
            after.extend(sorted(new))
            differing.extend(sorted(before ^ new))
            metadata["tags"] = list(after)

        await change_stored_metadata(self.redis_client, fact_id, apply, create=True)
        return after, differing

    async def add_tags_to_fact(self, fact_id: str, tags: List[str]) -> Dict[str, Any]:
        """Add tags to a fact (Issue #398: refactored)."""
        try:
            normalized_tags = self._normalize_tags(tags)
            if not normalized_tags:
                return {"status": "error", "message": "No valid tags provided"}

            if not await asyncio.to_thread(self.redis_client.exists, f"fact:{fact_id}"):
                return {"status": "error", "message": FACT_NOT_FOUND, "fact_id": fact_id}

            after, added = await self._set_fact_tags(fact_id, lambda current: current | set(normalized_tags))

            await asyncio.gather(
                *[asyncio.to_thread(self.redis_client.sadd, f"tag:{tag}", fact_id) for tag in normalized_tags]
            )

            logger.info("Added tags %s to fact %s", normalized_tags, fact_id)
            return {"status": "success", "tags": after, "tags_added": added}

        except FactNotWritten as refused:
            return {**refusal(refused), "fact_id": fact_id}
        except Exception as e:
            logger.error("Failed to add tags to fact %s: %s", fact_id, e)
            return {"status": "error", "message": "Tag operation failed"}

    async def remove_tags_from_fact(self, fact_id: str, tags: List[str]) -> Dict[str, Any]:
        """Remove tags from a fact (Issue #398: refactored)."""
        try:
            normalized_tags = self._normalize_tags(tags)
            if not normalized_tags:
                return {"status": "error", "message": "No valid tags provided"}

            if not await asyncio.to_thread(self.redis_client.exists, f"fact:{fact_id}"):
                return {"status": "error", "message": FACT_NOT_FOUND, "fact_id": fact_id}

            after, removed = await self._set_fact_tags(fact_id, lambda current: current - set(normalized_tags))

            await asyncio.gather(
                *[asyncio.to_thread(self.redis_client.srem, f"tag:{tag}", fact_id) for tag in normalized_tags]
            )

            logger.info("Removed tags %s from fact %s", normalized_tags, fact_id)
            return {"status": "success", "tags": after, "tags_removed": removed}

        except FactNotWritten as refused:
            return {**refusal(refused), "fact_id": fact_id}
        except Exception as e:
            logger.error("Failed to remove tags from fact %s: %s", fact_id, e)
            return {"status": "error", "message": "Tag operation failed"}

    async def get_fact_tags(self, fact_id: str) -> Dict[str, Any]:
        """
        Get all tags for a fact.

        Args:
            fact_id: Fact ID

        Returns:
            Dict with tags list
        """
        try:
            fact_key = f"fact:{fact_id}"
            metadata_json = await asyncio.to_thread(self.redis_client.hget, fact_key, "metadata")

            if not metadata_json:
                return {"status": "error", "message": FACT_NOT_FOUND, "fact_id": fact_id}

            metadata = json.loads(metadata_json)
            tags = metadata.get("tags", [])

            return {"status": "success", "fact_id": fact_id, "tags": tags}

        except Exception as e:
            logger.error("Failed to get tags for fact %s: %s", fact_id, e)
            return {"status": "error", "message": "Tag operation failed"}

    async def search_facts_by_tags(
        self, tags: List[str], match_all: bool, limit: int, offset: int, category: str | None = None
    ) -> Dict[str, Any]:
        """The servable facts carrying *tags*, paged in id order; ``total_count`` counts them before paging."""
        try:
            result = await self._get_fact_ids_by_tags(tags, match_all=match_all)
            if not result["success"]:
                return {"status": "error", "message": "Tag operation failed"}
            ids, keep = sorted(result["fact_ids"]), functools.partial(matches_category, category=category)
            redis = self.redis()  # type: ignore[attr-defined]
            facts, total = await facts_page_by_id(redis, ids, keep, offset, limit)
            return {"status": "success", "facts": facts, "total_count": total}
        except Exception as e:
            logger.error("Failed to search facts by tags: %s", e)
            return {"status": "error", "message": "Tag operation failed"}

    async def list_all_tags(self, prefix: str | None = None, limit: int | None = None) -> Dict[str, Any]:
        """List tags by fact count; ``total_count`` counts all that match *prefix*, before *limit*."""
        try:
            # Scanned here: _scan_redis_keys_async answers a Redis outage with no keys (#24297)
            scan = self.redis().scan_iter(match="tag:*")  # type: ignore[attr-defined]
            keys = {decode_redis_value(key) async for key in scan}
            tag_keys = [key for key in keys if key.startswith(f"tag:{prefix or ''}")]

            # Issue #370: Fetch all tag counts in parallel
            async def get_tag_info(tag_key):
                """Get tag name and count."""
                count = await asyncio.to_thread(self.redis_client.scard, tag_key)
                return {"tag": tag_key.removeprefix("tag:"), "fact_count": count}

            tags_info = await asyncio.gather(*[get_tag_info(tag_key) for tag_key in tag_keys])
            # Sort by fact count descending, then by name
            tags_info.sort(key=lambda x: (-x["fact_count"], x["tag"]))

            return {"status": "success", "total_count": len(tags_info), "tags": tags_info[:limit]}

        except Exception as e:
            logger.error("Failed to list all tags: %s", e)
            return {"status": "error", "message": "Tag operation failed"}

    def _build_bulk_tag_result(self, fact_id: str, result: Any, operation: str) -> tuple:
        """Build single result for bulk tag operation (Issue #398: extracted)."""
        if isinstance(result, Exception):
            return False, {"fact_id": fact_id, "success": False, "error": str(result)}
        if result.get("status") == "success":
            tags_key = "tags_added" if operation == "add" else "tags_removed"
            return True, {
                "fact_id": fact_id,
                "success": True,
                "tags_affected": result.get(tags_key, []),
            }
        return False, {
            "fact_id": fact_id,
            "success": False,
            "error": result.get("message", "Unknown error"),
        }

    def _determine_bulk_status(self, processed: int, failed: int) -> str:
        """Determine overall bulk operation status (Issue #398: extracted)."""
        if failed == 0:
            return "success"
        return "partial_success" if processed > 0 else "error"

    async def bulk_tag_facts(self, fact_ids: List[str], tags: List[str], operation: str = "add") -> Dict[str, Any]:
        """Add or remove tags from multiple facts (Issue #398: refactored)."""
        try:
            if operation not in ("add", "remove"):
                return {
                    "status": "error",
                    "message": f"Invalid operation: {operation}. Must be 'add' or 'remove'",
                }
            fact_ids = list(dict.fromkeys(fact_ids))  # a fact named twice would refuse itself
            tag_method = self.add_tags_to_fact if operation == "add" else self.remove_tags_from_fact
            results = await asyncio.gather(
                *[tag_method(fact_id, tags) for fact_id in fact_ids],
                return_exceptions=True,
            )

            processed_count = 0
            failed_count = 0
            per_fact_results = []
            for fact_id, result in zip(fact_ids, results):
                success, detail = self._build_bulk_tag_result(fact_id, result, operation)
                per_fact_results.append(detail)
                if success:
                    processed_count += 1
                else:
                    failed_count += 1

            logger.info(
                "Bulk %s tags: %d/%d succeeded",
                operation,
                processed_count,
                len(fact_ids),
            )
            return {
                "status": self._determine_bulk_status(processed_count, failed_count),
                "operation": operation,
                "processed_count": processed_count,
                "failed_count": failed_count,
                "total_facts": len(fact_ids),
                "results": per_fact_results,
            }
        except Exception as e:
            logger.error("Bulk tag operation failed: %s", e)
            return {"status": "error", "message": "Tag operation failed"}

    # =========================================================================
    # TAG MANAGEMENT CRUD OPERATIONS (Issue #409)
    # =========================================================================

    async def _get_fact_ids_for_tag_key(self, tag_key: str) -> List[str]:
        """Get fact IDs from a tag key (Issue #398: extracted)."""
        fact_ids = await asyncio.to_thread(self.redis_client.smembers, tag_key)
        return [decode_redis_value(fid) for fid in fact_ids]

    async def _change_each(self, fact_ids, change_one) -> tuple[int, set, str]:
        """``change_one`` on every fact: how many changed, which were refused, and why."""
        changed, refused_ids, reason = 0, set(), ""
        for fact_id in fact_ids:
            try:
                changed += await change_one(fact_id)
            except FactNotWritten as refused:
                refused_ids.add(fact_id)
                reason = refused.reason
        return changed, refused_ids, reason

    async def _retire_tag(self, tag: str, fact_ids, refused_ids: set) -> None:
        """Take *tag*'s set down to the refused facts; with none refused the set goes."""
        if not refused_ids:
            await asyncio.to_thread(self.redis_client.delete, f"tag:{tag}")
        elif done := set(fact_ids) - refused_ids:
            await asyncio.to_thread(self.redis_client.srem, f"tag:{tag}", *done)

    def _tag_change_outcome(self, changed: int, refused_ids: set, reason: str, message: str) -> Dict[str, Any]:
        """The counts and message of a tag change over many facts; never reads as full when one was refused."""
        outcome = {"success": True, "affected_count": changed, "message": message}
        if refused_ids:
            outcome["status"] = self._determine_bulk_status(changed, len(refused_ids))
            outcome["not_changed_count"] = len(refused_ids)
            outcome["message"] = f"{changed} facts updated, {len(refused_ids)} not changed: {reason}"
        return outcome

    async def _update_fact_tag_rename(self, fact_id: str, old_tag: str, new_tag: str) -> bool:
        """Update a single fact's tags for rename (Issue #398: extracted)."""

        def rename(metadata: dict) -> None:
            metadata["tags"] = list(set(metadata.get("tags", [])) - {old_tag} | {new_tag})

        return await change_stored_metadata(self.redis_client, fact_id, rename)

    def _validate_rename_tags(self, old_tag: str, new_tag: str) -> tuple[str, str, Dict[str, Any] | None]:
        """Validate and normalize tag names for rename operation. Issue #620."""
        old_tag = old_tag.lower().strip()
        new_tag = new_tag.lower().strip()

        if not old_tag or not new_tag:
            return (
                old_tag,
                new_tag,
                {"success": False, "message": "Tags cannot be empty"},
            )
        if old_tag == new_tag:
            return (
                old_tag,
                new_tag,
                {
                    "success": False,
                    "message": "Old and new tag names are identical",
                },
            )
        return old_tag, new_tag, None

    async def _finalize_tag_rename(
        self, old_tag: str, new_tag: str, fact_ids: List[str], updated_count: int, refused_ids: set, reason: str
    ) -> Dict[str, Any]:
        """Finalize tag rename by updating Redis keys and returning result. Issue #620."""
        if done := set(fact_ids) - refused_ids:
            await asyncio.to_thread(self.redis_client.sadd, f"tag:{new_tag}", *done)
        await self._retire_tag(old_tag, fact_ids, refused_ids)

        logger.info("Renamed tag '%s' to '%s', updated %d facts", old_tag, new_tag, updated_count)

        message = f"Tag renamed successfully, {updated_count} facts updated"
        outcome = self._tag_change_outcome(updated_count, refused_ids, reason, message)
        return {**outcome, "old_tag": old_tag, "new_tag": new_tag}

    async def rename_tag(self, old_tag: str, new_tag: str) -> Dict[str, Any]:
        """Rename a tag globally across all facts (Issue #398: refactored)."""
        try:
            old_tag, new_tag, error = self._validate_rename_tags(old_tag, new_tag)
            if error:
                return error

            old_tag_key = f"tag:{old_tag}"
            exists = await asyncio.to_thread(self.redis_client.exists, old_tag_key)
            if not exists:
                return {"success": False, "message": f"Tag '{old_tag}' not found"}

            fact_ids = await self._get_fact_ids_for_tag_key(old_tag_key)

            if not fact_ids:
                await asyncio.to_thread(self.redis_client.delete, old_tag_key)
                return {
                    "success": True,
                    "message": "Tag had no facts",
                    "affected_count": 0,
                }

            rename_one = functools.partial(self._update_fact_tag_rename, old_tag=old_tag, new_tag=new_tag)
            changes = await self._change_each(fact_ids, rename_one)
            return await self._finalize_tag_rename(old_tag, new_tag, fact_ids, *changes)

        except Exception as e:
            logger.error("Failed to rename tag '%s' to '%s': %s", old_tag, new_tag, e)
            return {"success": False, "message": "Tag operation failed"}

    async def _remove_tag_from_fact_metadata(self, fact_id: str, tag: str) -> bool:
        """Remove a single tag from a fact's metadata (Issue #398: extracted)."""

        def remove(metadata: dict) -> bool:
            tags = set(metadata.get("tags", []))
            metadata["tags"] = list(tags - {tag})
            return tag in tags  # False: nothing to write

        return await change_stored_metadata(self.redis_client, fact_id, remove)

    async def delete_tag_globally(self, tag: str) -> Dict[str, Any]:
        """Delete a tag from all facts globally (Issue #398: refactored)."""
        try:
            tag = tag.lower().strip()
            if not tag:
                return {"success": False, "message": "Tag cannot be empty"}

            tag_key = f"tag:{tag}"
            exists = await asyncio.to_thread(self.redis_client.exists, tag_key)
            if not exists:
                return {"success": False, "message": f"Tag '{tag}' not found"}

            fact_ids = await self._get_fact_ids_for_tag_key(tag_key)

            remove_one = functools.partial(self._remove_tag_from_fact_metadata, tag=tag)
            removed_count, refused_ids, reason = await self._change_each(fact_ids, remove_one)
            await self._retire_tag(tag, fact_ids, refused_ids)

            logger.info("Deleted tag '%s' globally, removed from %d facts", tag, removed_count)

            message = f"Tag '{tag}' deleted, removed from {removed_count} facts"
            return {**self._tag_change_outcome(removed_count, refused_ids, reason, message), "tag": tag}

        except Exception as e:
            logger.error("Failed to delete tag '%s' globally: %s", tag, e)
            return {"success": False, "message": "Tag operation failed"}

    async def _collect_fact_ids_from_tags(self, tags: List[str]) -> tuple:
        """Collect fact IDs from multiple tags (Issue #398: extracted)."""
        all_fact_ids = set()
        existing_tags = []

        for tag in tags:
            tag_key = f"tag:{tag}"
            exists = await asyncio.to_thread(self.redis_client.exists, tag_key)
            if exists:
                existing_tags.append(tag)
                fact_ids = await asyncio.to_thread(self.redis_client.smembers, tag_key)
                for fid in fact_ids:
                    all_fact_ids.add(decode_redis_value(fid))

        return all_fact_ids, existing_tags

    async def _update_fact_tags_for_merge(self, fact_ids: set, source_tags: List[str], target_tag: str) -> tuple:
        """Update fact metadata for tag merge (Issue #398: extracted); see ``_change_each`` for the answer."""

        def merge(metadata: dict) -> None:
            metadata["tags"] = list(set(metadata.get("tags", [])) - set(source_tags) | {target_tag})

        return await self._change_each(
            fact_ids, functools.partial(change_stored_metadata, self.redis_client, change=merge)
        )

    async def _update_tag_indices_for_merge(
        self, fact_ids: set, source_tags: List[str], target_tag: str, refused_ids: set
    ) -> None:
        """Update tag indices after merge (Issue #398: extracted)."""
        if done := set(fact_ids) - refused_ids:
            await asyncio.to_thread(self.redis_client.sadd, f"tag:{target_tag}", *done)
        for source_tag in source_tags:
            await self._retire_tag(source_tag, fact_ids, refused_ids)

    def _validate_merge_inputs(self, source_tags: List[str], target_tag: str) -> tuple[Dict | None, List[str], str]:
        """Validate merge inputs, returns (error_response, normalized_sources, target)."""
        source_tags = self._normalize_tags(source_tags)
        target_tag = target_tag.lower().strip()

        if not source_tags:
            return {"success": False, "message": "No source tags provided"}, [], ""
        if not target_tag:
            return {"success": False, "message": "Target tag cannot be empty"}, [], ""

        source_tags = [t for t in source_tags if t != target_tag]
        if not source_tags:
            return (
                {
                    "success": True,
                    "message": "No tags to merge (source equals target)",
                    "affected_count": 0,
                },
                [],
                "",
            )

        return None, source_tags, target_tag

    async def merge_tags(self, source_tags: List[str], target_tag: str) -> Dict[str, Any]:
        """Merge multiple source tags into a single target tag (Issue #398: refactored)."""
        try:
            error, source_tags, target_tag = self._validate_merge_inputs(source_tags, target_tag)
            if error:
                return error

            all_fact_ids, existing_source_tags = await self._collect_fact_ids_from_tags(source_tags)

            if not all_fact_ids:
                return {
                    "success": True,
                    "message": "No facts found with source tags",
                    "affected_count": 0,
                }

            changed, refused_ids, reason = await self._update_fact_tags_for_merge(
                all_fact_ids, existing_source_tags, target_tag
            )
            await self._update_tag_indices_for_merge(all_fact_ids, existing_source_tags, target_tag, refused_ids)

            logger.info("Merged tags %s into '%s', updated %d facts", existing_source_tags, target_tag, changed)

            message = f"Merged {len(existing_source_tags)} tags into '{target_tag}', {changed} facts updated"
            outcome = self._tag_change_outcome(changed, refused_ids, reason, message)
            return {**outcome, "source_tags": existing_source_tags, "target_tag": target_tag}

        except Exception as e:
            logger.error("Failed to merge tags into '%s': %s", target_tag, e)
            return {"success": False, "message": "Tag operation failed"}

    async def _get_paginated_fact_ids_for_tag(self, tag_key: str, offset: int, limit: int) -> tuple:
        """Get paginated fact IDs for a tag (Issue #398: extracted)."""
        total_count = await asyncio.to_thread(self.redis_client.scard, tag_key)
        all_fact_ids = await asyncio.to_thread(self.redis_client.smembers, tag_key)
        fact_ids = [decode_redis_value(fid) for fid in all_fact_ids]
        fact_ids.sort()
        return fact_ids[offset : offset + limit], total_count

    async def _fetch_fact_details(self, fact_ids: List[str], include_content: bool) -> List[Dict[str, Any]]:
        """Fetch fact details for given IDs (Issue #398: extracted)."""
        facts = []
        for fact_id in fact_ids:
            fact_key = f"fact:{fact_id}"
            fact_data = await asyncio.to_thread(self.redis_client.hgetall, fact_key)
            if fact_data:
                fact_info = {"id": fact_id}
                metadata_json = fact_data.get(b"metadata") or fact_data.get("metadata")
                if metadata_json:
                    metadata_json = decode_redis_value(metadata_json)
                    fact_info["metadata"] = json.loads(metadata_json)
                if include_content:
                    content = fact_data.get(b"content") or fact_data.get("content")
                    if content:
                        content = decode_redis_value(content)
                        fact_info["content"] = content
                facts.append(fact_info)
        return facts

    async def get_facts_by_tag(
        self,
        tag: str,
        limit: int = 50,
        offset: int = 0,
        include_content: bool = False,
    ) -> Dict[str, Any]:
        """Get all facts with a specific tag (Issue #398: refactored)."""
        try:
            tag = tag.lower().strip()
            if not tag:
                return {"success": False, "message": "Tag cannot be empty"}

            tag_key = f"tag:{tag}"
            exists = await asyncio.to_thread(self.redis_client.exists, tag_key)
            if not exists:
                return {
                    "success": True,
                    "tag": tag,
                    "facts": [],
                    "total_count": 0,
                    "limit": limit,
                    "offset": offset,
                }

            paginated_ids, total_count = await self._get_paginated_fact_ids_for_tag(tag_key, offset, limit)
            facts = await self._fetch_fact_details(paginated_ids, include_content)

            return {
                "success": True,
                "tag": tag,
                "facts": facts,
                "total_count": total_count,
                "returned_count": len(facts),
                "limit": limit,
                "offset": offset,
                "has_more": offset + limit < total_count,
            }

        except Exception as e:
            logger.error("Failed to get facts by tag '%s': %s", tag, e)
            return {"success": False, "message": "Tag operation failed"}

    async def get_tag_info(self, tag: str) -> Dict[str, Any]:
        """
        Get detailed information about a specific tag.

        Args:
            tag: Tag name to get info for

        Returns:
            Dict with tag information including usage count
        """
        try:
            # Normalize tag
            tag = tag.lower().strip()
            if not tag:
                return {"success": False, "message": "Tag cannot be empty"}

            tag_key = f"tag:{tag}"
            exists = await asyncio.to_thread(self.redis_client.exists, tag_key)

            if not exists:
                return {"success": False, "message": f"Tag '{tag}' not found"}

            # Get fact count
            fact_count = await asyncio.to_thread(self.redis_client.scard, tag_key)

            return {
                "success": True,
                "tag": tag,
                "fact_count": fact_count,
            }

        except Exception as e:
            logger.error("Failed to get tag info for '%s': %s", tag, e)
            return {"success": False, "message": "Tag operation failed"}

    # =========================================================================
    # HELPER METHODS
    # =========================================================================

    # Method references needed from other mixins
    async def _get_fact_ids_by_tags(self, tags: List[str], match_all: bool = True):
        """Get fact IDs by tags - implemented in search mixin."""
        raise NotImplementedError("Should be implemented in composed class")

    async def _scan_redis_keys_async(self, pattern: str):
        """Scan Redis keys - implemented in base class."""
        raise NotImplementedError("Should be implemented in composed class")
