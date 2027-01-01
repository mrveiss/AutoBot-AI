# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Knowledge Base Versioning Module

Issue #414: Implements fact version history tracking and reversion.

Features:
- Track changes to facts over time
- Store configurable number of versions
- Revert to previous versions
- View version history and diffs
"""

import asyncio
import json
from typing import TYPE_CHECKING, Any, Dict, List

from autobot_shared.fact_key_families import FACT_VERSION_META_PREFIX, FACT_VERSIONS_PREFIX
from autobot_shared.redis_utils import decode_redis_value
from autobot_shared.secret_redaction import redact_content
from autobot_shared.time_utils import utc_timestamp
from knowledge.ingest_sanitize import (
    CREDENTIAL_REDACTED,
    INJECTION_ROUTE,
    INJECTION_RULES_HIT,
    INJECTION_SANITIZED,
    redact_url_metadata_fields,
)
from knowledge.vector_metadata_sync import SEARCH_FILTER_KEYS
from knowledge.vector_repair import VECTORIZATION_STATE_FIELDS

if TYPE_CHECKING:
    import redis

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

# Maximum versions to keep per fact
MAX_VERSIONS = 20

#: What a revert leaves as it is today, whatever the old version recorded: who may see the fact, its quarantine
#: and review state, what keeps it from being cleaned up, and what the write path derives itself (#19144).
KEPT_ON_REVERT = SEARCH_FILTER_KEYS.union(
    VECTORIZATION_STATE_FIELDS,
    ("board_id", "company_id", "tenant_id"),
    ("requires_human_review", "verification_method", "verified_by", "verified_at", "quality_score"),
    ("promoted_at", "promotion_confidence", "promotion_evidence_count"),
    (INJECTION_ROUTE, INJECTION_SANITIZED, INJECTION_RULES_HIT, CREDENTIAL_REDACTED),
    ("preserve", "important", "pinned", "unique_key", "source_connector_id", "source_session_id"),
    ("fact_id", "category", "category_id", "content_fingerprint"),
)


class VersioningMixin:
    """
    Version history mixin for knowledge base facts.

    Issue #414: Provides version tracking for facts with ability to
    view history and revert to previous versions.

    Features:
    - Automatic version creation on fact updates
    - Configurable version limit per fact
    - Version comparison/diff
    - Revert to any previous version
    """

    # Type hints for attributes from base class
    redis_client: "redis.Redis"

    # Redis key patterns
    VERSION_PREFIX = FACT_VERSIONS_PREFIX
    VERSION_META = FACT_VERSION_META_PREFIX

    async def _get_next_version_number(self, version_meta_key: str) -> int:
        """Get next version number for a fact (Issue #398: extracted)."""
        current_version = await asyncio.to_thread(self.redis_client.hget, version_meta_key, "current_version")
        return int(current_version) + 1 if current_version else 1

    async def _store_version_data(self, fact_id: str, version_data: Dict, version_num: int) -> None:
        """Store version data in Redis (Issue #398: extracted)."""
        version_list_key = f"{self.VERSION_PREFIX}{fact_id}"
        version_meta_key = f"{self.VERSION_META}{fact_id}"

        # Issue #619: lpush + ltrim must be sequential (ltrim depends on lpush),
        # but hset can run in parallel with them
        async def list_operations():
            await asyncio.to_thread(self.redis_client.lpush, version_list_key, json.dumps(version_data))
            await asyncio.to_thread(self.redis_client.ltrim, version_list_key, 0, MAX_VERSIONS - 1)

        async def meta_operation():
            await asyncio.to_thread(
                self.redis_client.hset,
                version_meta_key,
                mapping={
                    "current_version": str(version_num),
                    "total_versions": str(min(version_num, MAX_VERSIONS)),
                    "last_updated": utc_timestamp(),
                },
            )

        await asyncio.gather(list_operations(), meta_operation())

    async def create_version(
        self,
        fact_id: str,
        content: str,
        metadata: Dict[str, Any] = None,
        change_summary: str = None,
        created_by: str = None,
    ) -> Dict[str, Any]:
        """Create a new version for a fact (Issue #398: refactored)."""
        try:
            version_meta_key = f"{self.VERSION_META}{fact_id}"
            version_num = await self._get_next_version_number(version_meta_key)

            version_data = {
                "version": version_num,
                "content": content,
                "metadata": metadata or {},
                "created_at": utc_timestamp(),
                "created_by": created_by,
                "change_summary": change_summary,
            }

            await self._store_version_data(fact_id, version_data, version_num)

            logger.debug("Created version %d for fact %s", version_num, fact_id)
            return {"status": "success", "version": version_num, "fact_id": fact_id}

        except Exception as e:
            logger.error("Failed to create version for %s: %s", fact_id, e)
            return {"status": "error", "message": "Versioning operation failed"}

    async def _find_version_by_number(self, version_list_key: str, version: int) -> str:
        """Find specific version JSON by version number (Issue #398: extracted)."""
        all_versions = await asyncio.to_thread(self.redis_client.lrange, version_list_key, 0, -1)
        for v in all_versions:
            v_str = decode_redis_value(v)
            v_data = json.loads(v_str)
            if v_data.get("version") == version:
                return v_str
        return None

    async def get_version(self, fact_id: str, version: int = None) -> Dict[str, Any]:
        """Get a specific version of a fact (Issue #398: refactored)."""
        try:
            version_list_key = f"{self.VERSION_PREFIX}{fact_id}"

            if version is None:
                version_json = await asyncio.to_thread(self.redis_client.lindex, version_list_key, 0)
            else:
                version_json = await self._find_version_by_number(version_list_key, version)

            if not version_json:
                return {
                    "status": "error",
                    "message": f"Version {version} not found for fact {fact_id}",
                }

            version_json = decode_redis_value(version_json)

            return {
                "status": "success",
                "version": json.loads(version_json),
                "fact_id": fact_id,
            }

        except Exception as e:
            logger.error("Failed to get version for %s: %s", fact_id, e)
            return {"status": "error", "message": "Versioning operation failed"}

    def _parse_version_summary(self, v_raw: bytes) -> Dict[str, Any]:
        """Parse version data into summary format (Issue #398: extracted)."""
        v_str = decode_redis_value(v_raw)
        v_data = json.loads(v_str)
        return {
            "version": v_data.get("version"),
            "created_at": v_data.get("created_at"),
            "created_by": v_data.get("created_by"),
            "change_summary": v_data.get("change_summary"),
            "content_length": len(v_data.get("content", "")),
        }

    async def _get_total_version_count(self, fact_id: str) -> int:
        """Get total version count from metadata (Issue #398: extracted)."""
        version_meta_key = f"{self.VERSION_META}{fact_id}"
        meta = await asyncio.to_thread(self.redis_client.hgetall, version_meta_key)
        if meta:
            total_str = meta.get(b"total_versions") or meta.get("total_versions")
            if total_str:
                return int(decode_redis_value(total_str))
        return 0

    async def list_versions(self, fact_id: str, limit: int = 10) -> Dict[str, Any]:
        """List version history for a fact (Issue #398: refactored)."""
        try:
            version_list_key = f"{self.VERSION_PREFIX}{fact_id}"
            versions_raw = await asyncio.to_thread(self.redis_client.lrange, version_list_key, 0, limit - 1)

            versions = [self._parse_version_summary(v) for v in versions_raw]
            total_versions = await self._get_total_version_count(fact_id)

            return {
                "status": "success",
                "versions": versions,
                "total_versions": total_versions,
                "fact_id": fact_id,
            }

        except Exception as e:
            logger.error("Failed to list versions for %s: %s", fact_id, e)
            return {
                "status": "error",
                "message": "Versioning operation failed",
                "versions": [],
            }

    async def _apply_version_to_fact(self, fact_id: str, target_version: Dict[str, Any]) -> Dict[str, Any]:
        """Write the version's content and descriptive metadata as an ordinary update; returns its result."""
        # #13708: a version recorded before this fix (or by any path that bypassed
        # sanitize_fact_content) can carry a raw credential. Mutates target_version IN
        # PLACE (not just a local var): revert_to_version reads this same dict's
        # "content" again right after this returns, to record the revert itself
        # as a new version -- a local-only redaction left that second write raw.
        target_version["content"] = redact_content(target_version["content"])
        recorded = target_version.get("metadata") or {}
        restored = {key: value for key, value in recorded.items() if key not in KEPT_ON_REVERT}
        # update_fact, so the durable row, the access epoch, the vector rows and the indexes follow (#19144).
        return await self.update_fact(fact_id, content=target_version["content"], metadata=restored)

    async def _metadata_after_revert(self, fact_id: str) -> Dict[str, Any]:
        """What the entry holds now: the old version's category and access fields were not applied.

        The entry is already reverted here, so a failed read leaves the history row without metadata; it must
        not report the revert as failed.
        """
        try:
            stored = await self._read_fact_for_write(fact_id)
        except Exception as e:
            logger.warning(
                "Reverted %s, but its metadata could not be read for the history: %s", fact_id, type(e).__name__
            )
            return {}
        return redact_url_metadata_fields(dict(stored[1] if stored else {}))

    async def revert_to_version(self, fact_id: str, version: int, created_by: str = None) -> Dict[str, Any]:
        """Revert a fact to a previous version (Issue #398: refactored)."""
        try:
            result = await self.get_version(fact_id, version)
            if result.get("status") != "success":
                return result

            target_version = result["version"]
            applied = await self._apply_version_to_fact(fact_id, target_version)
            if applied.get("status") != "success":
                return applied

            revert_summary = f"Reverted to version {version}"
            if target_version.get("change_summary"):
                revert_summary += f": {target_version['change_summary']}"

            await self.create_version(
                fact_id=fact_id,
                content=target_version["content"],
                metadata=await self._metadata_after_revert(fact_id),
                change_summary=revert_summary,
                created_by=created_by,
            )

            logger.info("Reverted fact %s to version %d", fact_id, version)
            return {
                "status": "success",
                "fact_id": fact_id,
                "reverted_to": version,
                "message": f"Successfully reverted to version {version}",
            }

        except Exception as e:
            logger.error("Failed to revert %s to version %d: %s", fact_id, version, e)
            return {"status": "error", "message": "Versioning operation failed"}

    def _compare_metadata(self, meta_a: Dict, meta_b: Dict) -> Dict[str, List[str]]:
        """Compare metadata between two versions (Issue #398: extracted)."""
        added_keys = set(meta_b.keys()) - set(meta_a.keys())
        removed_keys = set(meta_a.keys()) - set(meta_b.keys())
        modified_keys = {k for k in meta_a.keys() & meta_b.keys() if meta_a[k] != meta_b[k]}
        return {
            "metadata_added": list(added_keys),
            "metadata_removed": list(removed_keys),
            "metadata_modified": list(modified_keys),
        }

    def _build_version_comparison_result(
        self, fact_id: str, version_a: int, version_b: int, v_a: Dict, v_b: Dict
    ) -> Dict[str, Any]:
        """Build comparison result structure (Issue #398: extracted)."""
        content_a = v_a.get("content", "")
        content_b = v_b.get("content", "")
        meta_changes = self._compare_metadata(v_a.get("metadata", {}), v_b.get("metadata", {}))
        return {
            "status": "success",
            "fact_id": fact_id,
            "version_a": {
                "version": version_a,
                "created_at": v_a.get("created_at"),
                "content_length": len(content_a),
            },
            "version_b": {
                "version": version_b,
                "created_at": v_b.get("created_at"),
                "content_length": len(content_b),
            },
            "changes": {
                "content_changed": content_a != content_b,
                "length_diff": len(content_b) - len(content_a),
                **meta_changes,
            },
        }

    async def compare_versions(self, fact_id: str, version_a: int, version_b: int) -> Dict[str, Any]:
        """Compare two versions of a fact (Issue #398: refactored)."""
        try:
            # Issue #619: Parallelize independent version fetches
            result_a, result_b = await asyncio.gather(
                self.get_version(fact_id, version_a),
                self.get_version(fact_id, version_b),
            )

            if result_a.get("status") != "success":
                return result_a
            if result_b.get("status") != "success":
                return result_b

            return self._build_version_comparison_result(
                fact_id, version_a, version_b, result_a["version"], result_b["version"]
            )

        except Exception as e:
            logger.error("Failed to compare versions for %s: %s", fact_id, e)
            return {"status": "error", "message": "Versioning operation failed"}

    async def get_version_count(self, fact_id: str) -> int:
        """Get the number of versions for a fact."""
        try:
            version_list_key = f"{self.VERSION_PREFIX}{fact_id}"
            count = await asyncio.to_thread(self.redis_client.llen, version_list_key)
            return count
        except Exception:
            return 0

    async def delete_version_history(self, fact_id: str) -> Dict[str, Any]:
        """
        Delete all version history for a fact.

        Use with caution - this cannot be undone.

        Args:
            fact_id: Fact ID to delete history for

        Returns:
            Dict with deletion result
        """
        try:
            version_list_key = f"{self.VERSION_PREFIX}{fact_id}"
            version_meta_key = f"{self.VERSION_META}{fact_id}"

            # Get count before deletion
            count = await self.get_version_count(fact_id)

            # Delete version list and metadata
            await asyncio.to_thread(self.redis_client.delete, version_list_key, version_meta_key)

            logger.info("Deleted %d versions for fact %s", count, fact_id)
            return {
                "status": "success",
                "fact_id": fact_id,
                "versions_deleted": count,
            }

        except Exception as e:
            logger.error("Failed to delete version history for %s: %s", fact_id, e)
            return {"status": "error", "message": "Versioning operation failed"}

    def ensure_initialized(self):
        """Ensure the knowledge base is initialized. Implemented in composed class."""
        raise NotImplementedError("Should be implemented in composed class")
