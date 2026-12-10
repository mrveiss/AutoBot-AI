# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One-shot refill of the per-source code graph after the #21010 update.

The graph is stored per registered source, and an install that predates #21010 holds only unscoped rows,
which no scoped reader returns -- so until each source is indexed again ``/impact`` answers ``indexed: false``
and ``code.*`` see nothing. Nothing else re-indexes on its own, so startup does: every registered source that
has a checkout but no completed build record in the graph is indexed, one at a time (concurrency 1) per
worker, off the startup path. A build that recorded failures (an unreadable file) is not complete, so a
restart retries it.

Idempotent -- a source that already has a complete graph is skipped, so a restart re-runs nothing -- and it
never deletes: the legacy unscoped rows are left for the approval-gated cleanup. Several workers share the
per-source run claim of the index dedup, so one source is built by one worker at a time and the others move on.
"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Any

from api.codebase_analytics.index_dedup import claim_run, release_run, source_key, start_keepalive
from autobot_shared.async_compat import fire_and_forget
from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


async def sources_missing_a_graph() -> list[Any]:
    """The registered sources with a checkout on disk and no completed build record in the code graph."""
    from api.codebase_analytics.code_graph_queries import graphed_source_ids
    from api.codebase_analytics.source_storage import list_sources

    graphed = await graphed_source_ids(complete_only=True)
    return [s for s in await list_sources() if s.id not in graphed and s.clone_path and Path(s.clone_path).is_dir()]


async def _index_claimed(source: Any, claim_id: str) -> bool | None:
    """Index one source whose run claim this worker holds; None = another worker built it meanwhile."""
    from api.codebase_analytics.code_graph_queries import graphed_source_ids
    from api.knowledge_code_indexing import create_index_task, run_code_index

    if source.id in await graphed_source_ids(complete_only=True):
        return None
    task_id = await create_index_task()
    run = asyncio.get_running_loop().create_task(run_code_index(task_id, source.id, source.clone_path, False))
    start_keepalive(source_key(source.id, source.clone_path), claim_id, run)  # a lost claim cancels this run only
    return await run


async def _backfill_one(source: Any) -> bool | None:
    """Claim the source (shared across workers), index it, release the claim. None = not ours to build."""
    key = source_key(source.id, source.clone_path)
    claim_id = uuid.uuid4().hex
    if await claim_run(key, claim_id):
        logger.info("Code-graph backfill: source %s is being built elsewhere, skipped", source.id)
        return None
    try:
        return await _index_claimed(source, claim_id)
    finally:
        await release_run(key, claim_id)


async def backfill_code_graphs() -> int:
    """Index each source lacking a graph, sequentially; returns how many runs succeeded."""
    succeeded = failed = 0
    for source in await sources_missing_a_graph():
        try:
            ok = await _backfill_one(source)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 -- one source failing must not stop the rest
            logger.warning("Code-graph backfill failed for source %s: %s", source.id, exc)
            ok = False
        if ok is not None:
            succeeded, failed = succeeded + ok, failed + (not ok)
    logger.info("Code-graph backfill: %d source(s) indexed, %d failed", succeeded, failed)
    return succeeded


async def _run_backfill() -> None:
    try:
        await backfill_code_graphs()
    except Exception as exc:  # noqa: BLE001 -- non-fatal: the post-sync trigger and the route still index
        logger.warning("Code-graph backfill aborted: %s", exc)


async def stop_code_graph_backfill(app: Any) -> None:
    """Cancel the backfill and wait for it, so it holds no executor or Redis pool when shutdown frees them."""
    task = getattr(app.state, "code_graph_backfill_task", None)
    if task is not None and not task.done():
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def start_code_graph_backfill(app: Any) -> None:
    """Schedule the backfill without blocking startup; the task is kept on ``app.state``."""
    app.state.code_graph_backfill_task = fire_and_forget(_run_backfill(), name="code_graph_backfill")
