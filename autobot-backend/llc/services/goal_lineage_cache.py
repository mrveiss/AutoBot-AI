# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Goal chains remembered between chat turns, and how a change drops them (#13803).

Keyed by ``(work item id, company id)``, so one company's chain never answers for another. The cache is
per process: a change made in another worker, or by a path that calls nothing here, shows after the TTL.
"""

from __future__ import annotations

from typing import Optional

from cachetools import TTLCache
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.after_commit import defer_until_commit
from autobot_shared.env_utils import env_int_clamped

#: How long a chain is reused; 0 reads it every time.
GOAL_LINEAGE_TTL_SECONDS = env_int_clamped("AUTOBOT_LLC_GOAL_LINEAGE_TTL_SECONDS", 60, min_v=0, max_v=3600)
_MAX_ENTRIES = 1024

lineages: TTLCache = TTLCache(maxsize=_MAX_ENTRIES, ttl=GOAL_LINEAGE_TTL_SECONDS)


def forget_lineages_after_commit(session: AsyncSession, key: Optional[tuple[str, str]] = None) -> None:
    """Once *session* commits, drop the chain under *key*, or every chain when no key is given."""

    def _forget() -> None:
        if key is None:
            lineages.clear()
        else:
            lineages.pop(key, None)

    defer_until_commit(session, _forget, "forget goal chains")
