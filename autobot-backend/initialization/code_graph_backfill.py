# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One-shot refill of the per-source code graph after the #21010 update.

The graph is stored per registered source, and an install that predates #21010 holds only unscoped rows,
which no scoped reader returns -- so until each source is indexed again ``/impact`` answers ``indexed: false``
and ``code.*`` see nothing. Nothing else re-indexes on its own, so startup does: every registered source that
has a checkout but no build record in the graph is indexed, one at a time (concurrency 1), off the startup path.

Idempotent -- a source that already has a graph is skipped, so a restart re-runs nothing -- and it never
deletes: the legacy unscoped rows are left for the approval-gated cleanup.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from autobot_shared.async_compat import fire_and_forget
from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


async def sources_missing_a_graph() -> list[Any]:
    """The registered sources with a checkout on disk and no build record in the code graph."""
    from api.codebase_analytics.code_graph_queries import graphed_source_ids
    from api.codebase_analytics.source_storage import list_sources

    graphed = await graphed_source_ids()
    return [s for s in await list_sources() if s.id not in graphed and s.clone_path and Path(s.clone_path).is_dir()]


async def backfill_code_graphs() -> int:
    """Index each source lacking a graph, sequentially; returns how many runs succeeded."""
    from api.knowledge_code_indexing import create_index_task, run_code_index

    succeeded = failed = 0
    for source in await sources_missing_a_graph():
        try:
            task_id = await create_index_task()
            ok = await run_code_index(task_id, source.id, source.clone_path, False)
        except Exception as exc:  # noqa: BLE001 -- one source failing must not stop the rest
            logger.warning("Code-graph backfill failed for source %s: %s", source.id, exc)
            ok = False
        succeeded, failed = succeeded + ok, failed + (not ok)
    logger.info("Code-graph backfill: %d source(s) indexed, %d failed", succeeded, failed)
    return succeeded


async def _run_backfill() -> None:
    try:
        await backfill_code_graphs()
    except Exception as exc:  # noqa: BLE001 -- non-fatal: the post-sync trigger and the route still index
        logger.warning("Code-graph backfill aborted: %s", exc)


def start_code_graph_backfill(app: Any) -> None:
    """Schedule the backfill without blocking startup; the task is kept on ``app.state``."""
    app.state.code_graph_backfill_task = fire_and_forget(_run_backfill(), name="code_graph_backfill")
