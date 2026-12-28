# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Shared utilities and constants for codebase analytics endpoints
"""

import asyncio
from pathlib import Path
from typing import Awaitable, Callable

from fastapi import Response

from autobot_shared.async_compat import fire_and_forget

# Issue #13470: ImportContext, STDLIB_MODULES, COMMON_THIRD_PARTY,
# INTERNAL_MODULE_PREFIXES and is_external_module moved to
# autobot_shared/code_graph/resolver.py, the module both this endpoint and
# services/knowledge/code_indexer.py import the resolver from. Re-exported
# here unchanged so existing importers (dependencies.py, import_tree.py,
# call_graph_resolution_test.py) do not need to change their import path.
from autobot_shared.code_graph import (
    COMMON_THIRD_PARTY,
    INTERNAL_MODULE_PREFIXES,
    STDLIB_MODULES,
    ImportContext,
    is_external_module,
)
from autobot_shared.logging_manager import get_logger
from autobot_shared.paths import project_root
from code_sources.source_access import resolve_git_repo_root
from utils.file_categorization import SKIP_DIRS

# Logger
logger = get_logger(__name__)

# Canonical skip dirs plus extras: virtualenv-style env dirs and archived code are not analysed.
EXCLUDED_DIRS = SKIP_DIRS | {".env", "archive", "env"}

# In-memory storage fallback
_in_memory_storage = {}

__all__ = [
    "COMMON_THIRD_PARTY",
    "EXCLUDED_DIRS",
    "INTERNAL_MODULE_PREFIXES",
    "STDLIB_MODULES",
    "ImportContext",
    "is_external_module",
    "filter_problems_by_file_existence",
    "get_project_root",
    "trigger_auto_index_if_unindexed",
]


def tag_source(response: Response, source_id: str) -> None:
    """Name the source a list or text result belongs to (#20513), where the body is not a dict."""
    response.headers["X-Source-Id"] = source_id


# Issue #12364: sources whose auto-index has already been fired this process
# lifetime, so a burst of concurrent panel requests against an unindexed
# source triggers exactly one background indexing job instead of a flood of
# duplicate ones queued behind each other.
_auto_index_inflight: set[str] = set()


async def _start_auto_index(source_id: str, source) -> None:
    """Trigger indexing; nothing started or queued means the next request retries."""
    from .sources import _trigger_indexing  # noqa: PLC0415

    if not await _trigger_indexing(source):
        _auto_index_inflight.discard(source_id)


async def trigger_auto_index_if_unindexed(source_id: "str | None") -> None:
    """Fire-and-forget background indexing for a source with no index yet.

    Issue #12364: The indexed store is the single source of truth for
    converged analytics panels, but a freshly-registered source (or one
    registered before auto-index-on-registration existed) has nothing in it
    until a job runs. Panels fall back to the live filesystem walk for that
    one request *and* call this helper so the index gets populated in the
    background -- the next request (and every panel sharing the index) is
    then served from ChromaDB without anyone running a manual step.

    No-op when source_id is falsy, already triggered this process lifetime,
    or the source cannot be resolved to a clone path.
    """
    if not source_id or source_id in _auto_index_inflight:
        return
    _auto_index_inflight.add(source_id)
    try:
        from code_sources.source_storage import get_source  # noqa: PLC0415

        source = await get_source(source_id)
        if not source or not source.clone_path:
            return

        await _start_auto_index(source_id, source)
    except Exception as exc:
        _auto_index_inflight.discard(source_id)
        logger.debug("Auto-index trigger failed for %s: %s", source_id, exc)


# Project root helper
def get_project_root() -> Path:
    """
    Get the project root directory via the canonical resolver (#18101).

    Returns:
        Path: Project root directory
    """
    return project_root()


def filter_problems_by_file_existence(
    problems: list[dict],
    root_path: "Path | str | None" = None,
) -> list[dict]:
    """
    Filter LLM-indexed problems to only those whose file_path exists on disk.

    Issue #2724: The analytics problems scanner can produce findings that
    reference file paths that do not exist in the indexed repository (hallucinated
    paths from LLM analysis).  This validator resolves each relative file_path
    against root_path and drops any finding whose path cannot be confirmed on
    disk.  Validated findings receive ``file_verified: True`` so callers can
    distinguish them from raw, unvalidated data.

    Args:
        problems: List of problem dicts as returned by ChromaDB queries.
                  Each dict may contain a ``file_path`` key with a relative
                  path string.
        root_path: Absolute base directory to resolve relative paths against.
                   Defaults to the project root when None or empty.

    Returns:
        Filtered list containing only problems whose file_path exists.
        Each retained problem gains ``file_verified: True``.
    """
    if not problems:
        return problems

    base = Path(root_path) if root_path else Path(resolve_git_repo_root())

    validated: list[dict] = []
    dropped = 0

    for problem in problems:
        fp = problem.get("file_path", "")
        if not fp:
            # No file_path — keep as-is (cannot validate)
            validated.append({**problem, "file_verified": False})
            continue

        full_path = (base / fp).resolve()
        if not full_path.is_relative_to(base.resolve()):
            dropped += 1
            logger.debug(
                "Dropping problem with path traversal outside root: %s (resolved: %s)",
                fp,
                full_path,
            )
            continue
        if full_path.exists():
            validated.append({**problem, "file_verified": True})
        else:
            dropped += 1
            logger.debug(
                "Dropping problem with non-existent file path: %s (resolved: %s)",
                fp,
                full_path,
            )

    if dropped:
        logger.info(
            "File path validation: dropped %d/%d problems with non-existent paths (#2724)",
            dropped,
            len(problems),
        )

    return validated


class RetryChain:
    """At most one background chain that re-runs ``attempt`` with a doubling delay until it returns False (#22435).

    ``attempt()`` returns True while work still waits. An attempt that raises is logged and retried at the next,
    longer delay: ``fire_and_forget`` only logs a failure, so an unguarded chain would end and strand the work.
    """

    def __init__(self, name: str) -> None:
        self._name = name
        self._task: asyncio.Task | None = None

    def pending(self) -> bool:
        """Whether a chain is live on the running loop; a task left by a closed loop is finished, not pending."""
        task = self._task
        return task is not None and not task.done() and task.get_loop() is asyncio.get_running_loop()

    def start(self, attempt: Callable[[], Awaitable[bool]], first_delay: float, max_delay: float) -> None:
        """Start the chain unless one is pending."""
        if not self.pending():
            self._task = fire_and_forget(self._run(attempt, first_delay, max_delay), name=self._name)

    async def _run(self, attempt: Callable[[], Awaitable[bool]], delay: float, max_delay: float) -> None:
        while True:
            await asyncio.sleep(delay)
            try:
                if not await attempt():
                    return
            except Exception:  # not BaseException: a cancel still ends the chain
                logger.warning("%s: attempt failed, retrying", self._name, exc_info=True)
            delay = min(delay * 2, max_delay)
