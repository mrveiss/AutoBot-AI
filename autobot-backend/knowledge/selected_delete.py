# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Delete exactly the facts a proposal listed, and keep the collections true to what is left (#21886, #21383).

Most facts belong to no collection (upload and ingest never write membership), so the selection is by fact id and
not by collection. The delete is the one maintenance uses: ``bulk_delete``, which removes a fact only while it is
still as it was listed. Only a fact that is gone afterwards is taken out of its collections, so one that stays
keeps every one of them.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, Dict, List

from autobot_shared.fact_key_families import FACT_COLLECTIONS_PREFIX
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value

logger = get_logger(__name__)


class SelectedFactsDeleteMixin:
    """The selected-facts delete of the knowledge base (membership-agnostic)."""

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

    async def _unlink_gone(self, fact_ids: Iterable[str]) -> tuple[List[str], List[str]]:
        """Unlink those of the facts that do not exist any more; returns them, and the ids it could not finish."""
        gone: List[str] = []
        unfinished: List[str] = []
        for fid in fact_ids:
            try:
                if await self._read_fact_for_write(fid) is None:
                    await self._unlink_from_collections(fid)
                    gone.append(fid)
            except Exception as exc:
                logger.error("Fact %s: its collections were not settled: %s", fid, type(exc).__name__)
                unfinished.append(fid)
        return gone, unfinished

    async def delete_selected_facts(self, listed: Mapping[str, str]) -> Dict[str, Any]:
        """Delete each fact of *listed* (id to fingerprint) that is still as listed.

        Answers ``deleted_ids``, ``left_ids`` (changed, or gone before), ``failed_ids`` and ``not_unlinked_ids``
        (facts whose collections could not be settled).
        """
        result = await self.bulk_delete(listed)
        _, unfinished = await self._unlink_gone(listed)
        return {
            "deleted_ids": result.get("deleted_ids", []),
            "left_ids": result.get("left_ids", []),
            "failed_ids": result.get("failed_ids", list(listed)),
            "not_unlinked_ids": unfinished,
        }
