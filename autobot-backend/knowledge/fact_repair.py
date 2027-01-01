# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The administrative repair of what Redis holds about facts (#24338).

The durable rows are the facts (``autobot_shared/store_authority.py``); this adds the Redis entries that are missing
and corrects the fact counters. No fact, row, key or vector is deleted, and the text and metadata of a fact that
Redis holds are not replaced. A fact with a hash and no row is left as it is; the next start adopts it.

The counters are moved by the difference between what they said and what was counted. A store or delete while the
counting runs can still leave them off by it.
"""

from __future__ import annotations

from typing import Any, Dict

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


async def repair_fact_projections(kb: Any) -> Dict[str, Any]:
    """Add the missing entries of every stored fact, then correct the counters; says what it could not restore."""
    rebuilt = await kb.rebuild_fact_projections()
    counters = _counters(await kb._verify_stats_consistency())  # after the rebuild: it counts the hashes
    not_rebuilt = [CATEGORY_MEMBERSHIP]
    if not getattr(kb, "ownership_manager", None):
        not_rebuilt.append(ACCESS_LISTS)
    complete = rebuilt["status"] == "success" and counters != "unchecked"
    report = {
        "status": "success" if complete else "incomplete",
        "rebuilt": rebuilt["rebuilt"],
        "failed": rebuilt["failed"],
        "counters": counters,
        "not_rebuilt": not_rebuilt,
    }
    logger.info("Fact projection repair: %s", report)
    return report
