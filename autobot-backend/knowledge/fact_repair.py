# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The administrative repair of what Redis holds about facts (#24338).

The durable rows are the facts (``autobot_shared/store_authority.py``); this adds the Redis entries that are missing
and corrects the fact counters. No fact, row, key or vector is deleted, and the text and metadata of a fact that
Redis holds are not replaced. A fact with a hash and no row is left as it is; the next start adopts it.

A row whose fact Redis does not hold at all can be what an earlier delete left behind, which removed Redis's copy
and kept the row. Those are counted and left alone until an administrator confirms that number (#24338).

The counters are moved by the difference between what they said and what was counted. A store or delete while the
counting runs can still leave them off by it.
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, Set

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

#: What no stored row holds, so a rebuild can't bring it back: which category a fact was put in.
CATEGORY_MEMBERSHIP = "category_membership"
#: The owner, shared, organization and group lists; not written while ownership is not initialised (#16685).
ACCESS_LISTS = "access_lists"


def _counters(checked: Dict[str, Any]) -> str:
    """What became of the counters, from ``_verify_stats_consistency``'s answer."""
    if checked.get("status") == "consistent":
        return "consistent"
    return "corrected" if checked.get("corrected") else "unchecked"


async def rows_without_entry(kb: Any) -> Set[str]:
    """The ids of stored rows for which Redis holds no fact."""
    from knowledge import fact_store  # lazy, as in fact_projection.py

    missing: Set[str] = set()
    async for batch in fact_store.iter_facts():
        pipe = kb.redis_client.pipeline()
        for fact in batch:
            pipe.hexists(f"fact:{fact['fact_id']}", "content")  # a hash of status notes alone is no fact
        found = await asyncio.to_thread(pipe.execute)
        missing.update(fact["fact_id"] for fact, held in zip(batch, found) if not held)
    return missing


async def repair_fact_projections(kb: Any, confirm_restore: int | None = None) -> Dict[str, Any]:
    """Add the missing entries of stored facts, then correct the counters; says what it could not restore.

    A fact Redis does not hold is restored only when *confirm_restore* is the number of such rows there are now.
    """
    missing = await rows_without_entry(kb)
    held_back = set() if confirm_restore == len(missing) else missing
    rebuilt = await kb.rebuild_fact_projections(skip=held_back)
    checked = await kb._verify_stats_consistency()  # after the rebuild: it counts the hashes
    counters = _counters(checked)
    vectors_checked = checked.get("actual_vectors", 0) is not None  # absent: the counters were not read at all
    not_rebuilt = [CATEGORY_MEMBERSHIP]
    if not getattr(kb, "ownership_manager", None):
        not_rebuilt.append(ACCESS_LISTS)
    complete = rebuilt["status"] == "success" and counters != "unchecked" and vectors_checked
    report = {
        "status": "success" if complete else "incomplete",
        "rebuilt": rebuilt["rebuilt"],
        "failed": rebuilt["failed"],
        "counters": counters,
        "vectors_checked": vectors_checked,
        "not_rebuilt": not_rebuilt,
        "awaiting_confirmation": len(held_back),
    }
    logger.info("Fact projection repair: %s", report)
    return report
