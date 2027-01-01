# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One startup documentation index run at a time, however many backend workers start (#24433)."""

from typing import Any

from autobot_shared.leader_lease import LeaderLease
from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

DOC_INDEX_RUN_KEY = "knowledge:doc_index:run"


async def index_alone(indexer: Any, lease: LeaderLease | None = None) -> Any:
    """``indexer.index_all()`` under the shared run lease; an empty result when another worker holds it.

    With no answer from Redis the run goes ahead unleased: a missing index is worse than a double run.
    """
    from services.knowledge.doc_indexer import IndexResult

    lease = lease or LeaderLease(DOC_INDEX_RUN_KEY, label="doc index run")
    held = await lease.hold_or_refresh()
    if held is False:
        logger.info("Doc Index: another worker is indexing; not starting a second run")
        return IndexResult()
    if held is None:
        return await indexer.index_all(force=False)
    return await lease.run_while_held(lambda: indexer.index_all(force=False))
