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
graph claim of the index dedup (the route and the post-sync trigger take it too), so one source is built by
one worker at a time and the others move on.
"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Any

from api.codebase_analytics.index_dedup import claim_run, graph_key, release_run, start_keepalive
from autobot_shared.async_compat import fire_and_forget
from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


async def sources_missing_a_graph() -> list[Any]:
    """The registered sources with a checkout on disk and no completed build record in the code graph."""
    from api.codebase_analytics.code_graph_queries import graphed_source_ids
    from api.codebase_analytics.source_storage import list_sources

    graphed = await graphed_source_ids(complete_only=True)
    return [s for s in await list_sources() if s.id not in graphed and s.clone_path and Path(s.clone_path).is_dir()]


async def _index_claimed(source: Any, task_id: str) -> bool | None:
    """Index one source whose graph claim this worker holds under ``task_id``; None = not ours to report.

    None covers a graph another worker built meanwhile, and a build whose claim was lost mid-run (the
    keepalive cancelled it): that is one source's outcome, so the backfill moves on to the next. A
    cancellation of the backfill itself still propagates.

    Awaiting ``run`` is also what orders the release after the writes: a cancelled ``run_code_index`` finishes
    its in-flight graph write (``call_collection`` drains it) before this returns, so ``_backfill_one`` gives the
    claim back only once no write of this build is still running (#22435). The write fence itself is the
    ``lease`` ``run_code_index`` hands the indexer; the check-then-write window it leaves is described there.
    """
    from api.codebase_analytics.code_graph_queries import graphed_source_ids
    from api.knowledge_code_indexing import create_index_task, run_code_index

    if source.id in await graphed_source_ids(complete_only=True):
        return None
    await create_index_task(task_id)  # the claim names this id, so a caller that attaches can follow it
    # Not forced (#23514): the hash-cache policy bump (``HASH_CACHE_POLICY``) discards every cache written before
    # failed files stopped being cached (#22435), so a surviving hash is trustworthy. Since #22435 a failed file's
    # hash is dropped, so this run re-reads exactly the failed and changed files, not the whole repo.
    run = asyncio.get_running_loop().create_task(
        run_code_index(task_id, source.id, source.clone_path, False, trigger="backfill")
    )
    start_keepalive(graph_key(source.id), task_id, run)  # a lost claim cancels this run only
    try:
        return await run
    except asyncio.CancelledError:
        if run.cancelled() and asyncio.current_task().cancelling() == 0:
            logger.warning("Code-graph backfill: the build of source %s lost its claim and was stopped", source.id)
            return None
        raise


async def _backfill_one(source: Any) -> bool | None:
    """Claim the source's graph build (shared across workers and triggers), index it, release. None = not ours."""
    key = graph_key(source.id)
    task_id = str(uuid.uuid4())
    if await claim_run(key, task_id):
        logger.info("Code-graph backfill: source %s is being built elsewhere, skipped", source.id)
        return None
    try:
        return await _index_claimed(source, task_id)
    finally:
        await release_run(key, task_id)


async def backfill_code_graphs() -> int:
    """Index each source lacking a graph, sequentially; returns how many runs succeeded."""
    succeeded = failed = 0
    for source in await sources_missing_a_graph():
        try:
            ok = await _backfill_one(source)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 -- one source failing must not stop the rest
            # With the traceback at error level: a programming error (a call that no longer matches its callee's
            # signature) must not read as an ordinary per-source failure.
            logger.exception("Code-graph backfill failed for source %s", source.id)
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
