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

import time

from fastapi import HTTPException

from autobot_shared.async_compat import fire_and_forget
from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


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


async def resolve_code_index_request(source_id: "str | None", user: "dict | None") -> tuple[str, str]:
    """The ``(source_id, root_dir)`` a code-graph index run covers (#21010).

    The graph is stored per registered source, so a run names its source: the id is required and well-formed
    (``require_source_id``), the caller must be allowed to use that source, and the directory is that source's
    checkout -- never a path the caller supplies, so nothing outside a registered source can be indexed.
    """
    from api.codebase_analytics.endpoints.shared import authorize_source_access, resolve_scan_root
    from api.source_scope import require_source_id

    try:
        checked = require_source_id(source_id, "code-graph index")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    await authorize_source_access(checked, user)
    return checked, str(await resolve_scan_root(checked))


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

    return CodeIndexer(
        collection=await require_code_graph_collection(),
        embed_model=doc_svc._embed_model,
        source_id=source_id,
    )


async def run_code_index(task_id: str, source_id: str, root_dir: str, force: bool) -> bool:
    """Index source files via AST-based CodeIndexer (#4912); True if the run succeeded, False if it was failed.

    The one coroutine the route, the post-sync trigger and the startup backfill all run (#21010).
    """
    from services.knowledge.task_status_manager import TaskStatusManager

    start_time = time.time()
    try:
        logger.info("[%s] Starting background code indexing (source=%s force=%s)...", task_id, source_id, force)
        code_indexer = await _init_indexer(task_id, source_id)
        if code_indexer is None:
            return False
        result = await code_indexer.index_directory(root_dir, force)
        # #13510: name the code this run could not read. Without it the caller sees
        await _report_success(task_id, root_dir, result, time.time() - start_time)
        return True
    except Exception as e:
        logger.error("[%s] Background code indexing failed: %s", task_id, e)
        await TaskStatusManager.fail_task(task_id=task_id, error_message=str(e))
        return False


def start_code_indexing(task_id: str, source_id: str, root_dir: str, force: bool) -> None:
    """Dispatch the background index, retaining the task.

    Not a bare ``asyncio.create_task``: the loop holds only a weak reference to a
    discarded task, so it can be collected mid-flight and an exception inside it
    has nowhere to surface -- the status row would sit at "running" forever.
    ``fire_and_forget`` keeps the reference and logs a failure.

    Lives here rather than at the route so the caller stays one line: that module
    sits at its size ceiling and may not grow (#5060).
    """
    fire_and_forget(
        run_code_index(task_id, source_id, root_dir, force),
        name=f"index_code:{task_id}",
    )


async def create_index_task() -> str:
    """Create the status row a code-graph index run reports through; returns its task id."""
    import uuid

    from services.knowledge.task_status_manager import TaskStatusManager

    task_id = str(uuid.uuid4())
    await TaskStatusManager.create_task(task_id=task_id, message="Code indexing started", total_items=0)
    return task_id


async def queue_code_index(source_id: str, root_dir: str, force: bool = False) -> str:
    """Create the status row and dispatch the background index of one source; returns the task id (#21010).

    The one entry the route, the post-sync trigger and the startup backfill share.
    """
    task_id = await create_index_task()
    start_code_indexing(task_id, source_id, root_dir, force)
    return task_id


async def trigger_code_graph_index(source_id: str, clone_path: str) -> None:
    """Start the code-graph (AST) index of a source's checkout after a sync; failure is logged, never raised (#21010).

    The graph is per source; without this nothing refills it after a sync, and ``/impact`` stays ``indexed: false``.
    """
    try:
        await queue_code_index(source_id, clone_path)
    except Exception as exc:
        logger.warning("Could not start code-graph indexing for %s: %s", source_id, exc)
