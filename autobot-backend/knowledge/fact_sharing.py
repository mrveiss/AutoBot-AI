# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Fact sharing between users (#689).

Split out of ``facts.py`` rather than added to it: that module is a
grandfathered large file whose exemption freezes the size it was granted for
(#14236), and sharing facts between users is a distinct concern from the
CRUD/dedup lifecycle the rest of that module covers. A share is decided inside
the fact's claim and saved through ``update_fact`` (#24316).
"""

import asyncio
import json
from datetime import datetime, timezone
from typing import Any, Dict, List

from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value
from knowledge.fact_claim import LIST_KEYS, FactNotWritten, fact_claim
from knowledge.search_filters import can_write_fact

logger = get_logger(__name__)


class FactSharingMixin:
    """Share facts with other users and look up what was shared with you."""

    async def share_facts(
        self,
        fact_ids: List[str],
        shared_with: List[str],
        shared_by: str,
        current_user: Dict,
    ) -> Dict[str, Any]:
        """Share specific facts with other users.

        Creates sharing indices and updates fact metadata with
        shared_with user IDs while preserving original ownership.

        Args:
            fact_ids: List of fact IDs to share
            shared_with: List of user IDs to share with
            shared_by: User ID of the person sharing
            current_user: The signed-in user; a fact is shared only if they may write it (#18795)

        Returns:
            Dict with sharing results
        """
        shared_count = 0
        errors, warnings = [], []

        for fact_id in fact_ids:
            try:
                if stale := await self._share_single_fact(fact_id, shared_with, shared_by, current_user):
                    warnings.append({"fact_id": fact_id, "warning": stale})
                shared_count += 1
            except FactNotWritten as refused:
                errors.append({"fact_id": fact_id, "error": refused.reason})
            except Exception as e:
                logger.error("Failed to share fact %s: %s", fact_id, e)
                errors.append({"fact_id": fact_id, "error": "Fact sharing failed"})

        answer = {"shared_count": shared_count, "errors": errors}
        return {**answer, "warnings": warnings} if warnings else answer

    async def _share_single_fact(
        self, fact_id: str, shared_with: List[str], shared_by: str, current_user: Dict
    ) -> str | None:
        """Share a single fact with users. Helper for share_facts (#689).
        #16709: routes through the canonical share_fact() index, not a second one
        that never set visibility=SHARED. Returns the warning of a share saved while search is behind."""
        ownership_manager = getattr(self, "ownership_manager", None)
        if ownership_manager is None:
            raise ValueError("Ownership management not available")

        async with fact_claim(fact_id):  # read, authorize, change and save as one step (#24316)
            raw = await asyncio.to_thread(self.redis_client.hget, "fact:%s" % fact_id, "metadata")
            if not raw:
                raise ValueError("Fact %s not found" % fact_id)
            raw_str = decode_redis_value(raw)
            metadata = json.loads(raw_str) if isinstance(raw_str, str) else raw_str
            if not can_write_fact(metadata, current_user):
                raise PermissionError("Only the owner or an admin may share fact %s" % fact_id)

            metadata = await ownership_manager.share_fact(fact_id, user_ids=shared_with, fact_metadata=metadata)
            changed = {key: metadata[key] for key in (*LIST_KEYS, "visibility") if key in metadata}
            changed["shared_by"] = shared_by
            changed["shared_at"] = datetime.now(tz=timezone.utc).isoformat()
            result = await self.update_fact(fact_id, metadata=changed)
            if result.get("search_stale"):  # saved; update_fact's fixed text says what lags
                return result["message"]
            if result.get("status") != "success":
                raise RuntimeError("Share of fact %s was not saved" % fact_id)
            return None

    async def get_shared_facts(self, user_id: str) -> List[Dict[str, Any]]:
        """Get all facts shared with a user (#689).
        #16709: reads the canonical index share_fact/set_owner write, not the
        second one check_access never agreed with.

        Args:
            user_id: Recipient user ID

        Returns:
            List of fact dicts with content and metadata
        """
        try:
            ownership_manager = getattr(self, "ownership_manager", None)
            if ownership_manager is None:
                return []
            fact_ids = await ownership_manager.get_shared_facts(user_id)
            return [fact for fid in fact_ids if (fact := self.get_fact(fid))]
        except Exception as e:
            logger.error("Failed to get shared facts for %s: %s", user_id, e)
            return []
