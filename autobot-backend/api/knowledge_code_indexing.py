# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Background worker for AST code-graph indexing (#4835, #4912, #17254).

Extracted from ``api/knowledge_population.py``, which sits exactly at its
recorded size ceiling and may not grow (#14236, #5060). Wiring the indexer's
route needed one line there, and a grandfathered file has none to spare -- so
the worker moves out rather than the ceiling moving up.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Literal

from fastapi import HTTPException

from autobot_shared.async_compat import fire_and_forget
from autobot_shared.logging_manager import get_logger
from services.knowledge.code_graph_records import WriteFenced

logger = get_logger(__name__)

# How a code-index run was started, named in its start log line (#23514).
IndexTrigger = Literal["backfill", "post-sync", "route"]

_SOURCE_ID_REFUSED = "source_id is required: 1-128 letters, digits, '.', '_' or '-'"
_RUN_FAILED = "Code indexing failed; the backend log has the details"
_NOTHING_INDEXED = "Code indexing failed: nothing could be indexed, {failed} failed; the backend log has the details"


def _coverage_note(unsupported: dict) -> str:
    """Name the code this run could not read (#13510).

    Without it the caller sees a skip count and no way to tell an under-covered
    graph from a complete one -- the whole point of counting these files instead
    of dropping them.
    """
    if not unsupported:
        return ""
    breakdown = ", ".join(f"{ext} x{count}" for ext, count in sorted(unsupported.items()))
    return f"; no extractor for {sum(unsupported.values())} code files ({breakdown})"


async def _report_success(task_id: str, root_dir: str, result, elapsed: float) -> None:
    """Complete the task and log the run, including what it could not read."""
    from services.knowledge.task_status_manager import TaskStatusManager

    unsupported = result.unsupported_extensions
    await TaskStatusManager.complete_task(
        task_id=task_id,
        message=(
            f"Successfully indexed {result.success} code nodes "
            f"({result.skipped} skipped, {result.failed} failed){_coverage_note(unsupported)}"
        ),
        items_processed=result.success,
        elapsed_seconds=elapsed,
    )
    logger.info(
        "[%s] Code indexing completed: root=%s success=%d failed=%d skipped=%d unsupported=%s (%.1fs)",
        task_id,
        root_dir,
        result.success,
        result.failed,
        result.skipped,
        dict(sorted(unsupported.items())) or "none",
        elapsed,
    )


async def _report_result(task_id: str, root_dir: str, result, elapsed: float) -> bool:
    """Record how the run ended; False when nothing was indexed or skipped and something failed (#24572)."""
    if result.failed and not (result.success or result.skipped):
        logger.error("[%s] Code indexing read nothing: root=%s failed=%d", task_id, root_dir, result.failed)
        await _fail_quietly(task_id, _NOTHING_INDEXED.format(failed=result.failed))
        return False
    await _report_success(task_id, root_dir, result, elapsed)
    return True


async def resolve_code_index_request(source_id: "str | None", user: "dict | None") -> tuple[str, str]:
    """The ``(source_id, root_dir)`` a code-graph index run covers (#21010).

    The graph is stored per registered source, so a run names its source: the id is required and well-formed
    (``require_source_id``), the caller must be allowed to use that source, and the directory is that source's
    checkout -- never a path the caller supplies, so nothing outside a registered source can be indexed.
    """
    from api.codebase_analytics.endpoints.shared import authorize_source_access, resolve_scan_root
    from api.source_scope import require_source_id

    if source_id is not None and not isinstance(source_id, str):
        raise HTTPException(status_code=422, detail="source_id must be a string")  # not a TypeError -> 500 (#22435)
    try:
        checked = require_source_id(source_id, "code-graph index")
    except ValueError:  # a fixed message: the refusal text is the validator's, not the client's (#17601)
        raise HTTPException(status_code=422, detail=_SOURCE_ID_REFUSED) from None
    await authorize_source_access(checked, user)
    return checked, str(await resolve_scan_root(checked))


def graph_lease(source_id: str, task_id: str):
    """The write fence of one graph build: raises ``WriteFenced`` once another task holds the source's claim (#22435).

    Awaited by the indexer immediately before every node, edge and provenance write, so a build whose claim
    expired stops writing at its next write instead of running to the end beside its replacement. It returns the
    write's ``InflightWrite`` scope: the write runs marked in flight, atomically with the ownership check, so a
    replacement build's claim is refused until this write has settled.
    """

    async def lease():
        from api.codebase_analytics.index_dedup import graph_key, holds_run
        from api.codebase_analytics.index_fence import InflightWrite

        if not await holds_run(graph_key(source_id), task_id):
            raise WriteFenced(f"{source_id}: the graph claim of {task_id} was lost")
        return InflightWrite(graph_key(source_id), task_id, WriteFenced)

    return lease


async def _init_indexer(task_id: str, source_id: str):
    """Build the CodeIndexer for a run; None after ``fail_task`` when the doc indexer cannot initialise."""
    from services.knowledge.code_indexer import CodeIndexer
    from services.knowledge.doc_indexer import get_doc_indexer_service
    from services.knowledge.task_status_manager import TaskStatusManager

    await TaskStatusManager.update_task(
        task_id=task_id, status="running", message="Initializing indexer...", progress_percent=5
    )
    doc_svc = get_doc_indexer_service()
    if not await doc_svc.initialize():
        logger.error("[%s] Indexer initialization failed", task_id)
        await TaskStatusManager.fail_task(task_id=task_id, error_message="Failed to initialize ChromaDB / embed model")
        return None
    await TaskStatusManager.update_task(
        task_id=task_id, status="running", message="Scanning and indexing source files...", progress_percent=10
    )
    # #17254: its OWN collection, not doc_svc's — rationale at the accessor.
    from api.codebase_analytics.storage import require_code_graph_collection

    return await asyncio.to_thread(  # the constructor reads the hash cache file (#22621)
        CodeIndexer,
        collection=await require_code_graph_collection(),
        embed_model=doc_svc._embed_model,
        source_id=source_id,
        lease=graph_lease(source_id, task_id),
    )


async def _fail_quietly(task_id: str, message: str) -> None:
    """Record a failed status; a store failure is logged, never masks a cancel being handled."""
    from services.knowledge.task_status_manager import TaskStatusManager

    try:
        await TaskStatusManager.fail_task(task_id=task_id, error_message=message)
    except Exception as exc:  # noqa: BLE001 -- the CancelledError being handled must still propagate
        logger.warning("[%s] Could not record the failed status: %s", task_id, exc)


def _log_start(task_id: str, source_id: str, trigger: IndexTrigger, force: bool) -> None:
    """The one line that says how a run was started, so a full re-embed is never anonymous (#23514)."""
    message = "[%s] Starting background code indexing (source=%s trigger=%s force=%s)..."
    logger.info(message, task_id, source_id, trigger, force)


async def run_code_index(task_id: str, source_id: str, root_dir: str, force: bool, *, trigger: IndexTrigger) -> bool:
    """Index source files via AST-based CodeIndexer (#4912); True if the run succeeded, False if it was failed.

    The one coroutine the route, the post-sync trigger and the startup backfill all run (#21010); ``trigger`` names it.
    """
    from services.knowledge.task_status_manager import TaskStatusManager

    start_time = time.time()
    try:
        _log_start(task_id, source_id, trigger, force)
        code_indexer = await _init_indexer(task_id, source_id)
        if code_indexer is None:
            return False
        result = await code_indexer.index_directory(root_dir, force)
        return await _report_result(task_id, root_dir, result, time.time() - start_time)
    except asyncio.CancelledError:
        # The keepalive cancels a build that lost its claim, a shutdown cancels the rest: either way the row
        # must end terminal or the client polls "running" forever (#22435). The cancellation still propagates.
        await _fail_quietly(task_id, "Code indexing was cancelled before it finished")
        raise
    except WriteFenced as e:
        logger.warning("[%s] Code indexing superseded: %s", task_id, e)
        await TaskStatusManager.fail_task(task_id=task_id, error_message="Superseded: another build owns this source")
        return False
    except Exception:
        logger.exception("[%s] Background code indexing failed", task_id)
        await TaskStatusManager.fail_task(task_id=task_id, error_message=_RUN_FAILED)
        return False


async def _run_claimed(
    task_id: str, key: str, source_id: str, root_dir: str, force: bool, trigger: IndexTrigger
) -> bool:
    """Run the index of a source whose graph claim ``task_id`` holds, and give the claim back when it ends."""
    from api.codebase_analytics.index_dedup import release_run

    try:
        return await run_code_index(task_id, source_id, root_dir, force, trigger=trigger)
    finally:
        await release_run(key, task_id)


def start_code_indexing(task_id: str, source_id: str, root_dir: str, force: bool, trigger: IndexTrigger) -> None:
    """Dispatch the background index, retaining the task.

    Not a bare ``asyncio.create_task``: the loop holds only a weak reference to a
    discarded task, so it can be collected mid-flight and an exception inside it
    has nowhere to surface -- the status row would sit at "running" forever.
    ``fire_and_forget`` keeps the reference and logs a failure.

    Lives here rather than at the route so the caller stays one line: that module
    sits at its size ceiling and may not grow (#5060).
    """
    from api.codebase_analytics.index_dedup import graph_key, start_keepalive

    key = graph_key(source_id)
    run = _run_claimed(task_id, key, source_id, root_dir, force, trigger)
    task = fire_and_forget(run, name=f"index_code:{task_id}")
    start_keepalive(key, task_id, task)  # a build that lost its claim is cancelled, and releases it


async def create_index_task(task_id: "str | None" = None) -> str:
    """Create the status row a code-graph index run reports through; returns its task id."""
    from services.knowledge.task_status_manager import TaskStatusManager

    task_id = task_id or str(uuid.uuid4())
    await TaskStatusManager.create_task(task_id=task_id, message="Code indexing started", total_items=0)
    return task_id


async def queue_code_index(source_id: str, root_dir: str, force: bool = False, *, trigger: IndexTrigger) -> str:
    """Dispatch the background index of one source; returns the task id of the build that covers it (#21010).

    One graph build per source (#22435): the claim on ``graph_key(source_id)`` is taken here, so the
    route, the post-sync trigger and the startup backfill dedup in one place. A trigger that finds a
    build in flight starts nothing and returns that build's task id.
    """
    from api.codebase_analytics.index_dedup import CONTENDED, claim_run, graph_key, release_run

    task_id = str(uuid.uuid4())
    if holder := await claim_run(graph_key(source_id), task_id):
        if holder == CONTENDED:
            raise HTTPException(status_code=409, detail="Another worker is starting this source's code-graph build")
        logger.info("Code-graph build for %s already runs as %s: attached, nothing started", source_id, holder)
        return holder
    try:
        await create_index_task(task_id)
        start_code_indexing(task_id, source_id, root_dir, force, trigger)
    except Exception:
        await release_run(graph_key(source_id), task_id)
        raise
    return task_id


async def trigger_code_graph_index(source_id: str, clone_path: str) -> None:
    """Start the code-graph (AST) index of a source's checkout after a sync; failure is logged, never raised (#21010).

    The graph is per source; without this nothing refills it after a sync, and ``/impact`` stays ``indexed: false``.
    """
    try:
        await queue_code_index(source_id, clone_path, trigger="post-sync")
    except Exception as exc:
        logger.warning("Could not start code-graph indexing for %s: %s", source_id, exc)
