# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One place that says a `source_id` is required, and why (#17758).

Analytics storage keys, document ids, ChromaDB `where` filters and Celery
task-result prefixes all carried the same shape: ``f"...{source_id}..." if
source_id else <unscoped>``. Each fallback merged every project into one
namespace, in three directions:

* **read** -- a project's page is served another project's analysis, which is
  what #17758 reports;
* **write** -- the document lands where scoped readers never look and where any
  project's unscoped read does;
* **delete** -- ``codebase:*`` removes every project's keys, and doc ids without
  a source prefix collide so one project's document upserts over another's.
  That is data loss rather than disclosure.

The class was closed four times before -- #12330 (which built
``resolve_scan_root`` and whose docstring describes this exact leak), #12384,
#8436, #12393 -- and returned each time, because each fix converted the sites
known then and the policy lived in none of them. It lives here now, so a new
call site states the requirement by calling one function instead of re-deciding
it.
"""

from __future__ import annotations

import hashlib
import re
from typing import TYPE_CHECKING, Annotated

from fastapi import HTTPException, Query
from pydantic import Field

from autobot_shared.logging_manager import get_logger
from autobot_shared.source_id import (  # noqa: F401  (the prefix builders are re-exported)
    SOURCE_ID_PATTERN,
    require_source_id,
    scoped_prefix,
    source_scoped_prefix,
)
from autobot_shared.time_utils import parse_utc_iso

if TYPE_CHECKING:
    from utils.last_analysis_results import AnalysisSection  # which imports this module

logger = get_logger(__name__)

#: The query parameter, declared once. Every analytics route that scopes by
#: source uses this rather than spelling `Query(...)` again -- the reported
#: defect was `source_id: str = ""`, an optional parameter nothing read, and a
#: shared required type makes that spelling unavailable.
SourceIdQuery = Annotated[
    str,
    Query(
        min_length=1,
        pattern=SOURCE_ID_PATTERN,
        description="Required (#17758): the code source this result belongs to",
    ),
]


#: For a route that also has a source-free mode (inline code): its handler refuses the source mode without it (#23164).
OptionalSourceIdQuery = Annotated[str | None, Query(min_length=1, pattern=SOURCE_ID_PATTERN)]


#: The same required source id for a request BODY: a model field spells this, not `source_id: str = ""` (#20402).
SourceIdBody = Annotated[str, Field(pattern=SOURCE_ID_PATTERN, description="Required: the code source")]


#: ``openapi_extra`` for the routes whose result is not about one source: the source
#: list, the shared indexing queue, process-wide embedding counters. A route either
#: requires a source or carries this marker; the route guard
#: (``routes_require_source_20513_test.py``) fails on one that does neither, so
#: "does not need a source" is a stated decision and not an omission (#20513).
CROSS_SOURCE_OPENAPI = {"x-source-scope": "cross-source"}


_ANALYSIS_SCOPE = re.compile(r"^root-[0-9a-f]{16}$")


def analysis_scope(root_path: str) -> str:
    """The code-index source id an analysed root is indexed under; the tool has no registered source (#20402)."""
    return "root-" + hashlib.md5(root_path.encode(), usedforsecurity=False).hexdigest()[:16]


def is_analysis_scope(source_id: str) -> bool:
    """Whether *source_id* is a root-derived analysis scope; registered sources are UUIDs and never match."""
    return bool(_ANALYSIS_SCOPE.fullmatch(source_id))


def _source_readers():
    """The registry's two reads, imported where used: the registry belongs to the analytics module (#22290)."""
    from api.codebase_analytics.source_storage import get_source, get_source_or_none_if_unreadable

    return get_source, get_source_or_none_if_unreadable


async def source_is_gone(source_id: str) -> bool:
    """True only when the registry answers that it holds no such source; an unreadable registry is not "gone"."""
    try:
        get_source, _ = _source_readers()
        return await get_source(source_id) is None
    except Exception as exc:
        logger.warning("source %s: existence check skipped (%s)", source_id, type(exc).__name__)
        return False


async def predates_last_sync(source_id: str, completed_at: "str | None") -> bool:
    """Whether the source was re-synced after a stored result completed (#17982).

    ``completed_at`` is written by ``tasks/analytics_tasks._wrap`` and ``last_synced`` by
    ``endpoints/sources.py`` (``CodeSource.last_synced``), both as ISO-8601 UTC strings;
    ``parse_utc_iso`` reads a naive one as UTC so the two always compare.

    Unknown is "not stale": either timestamp missing or unparsable, no such source, or a
    registry that cannot be read (any failure: a connection error, a record that does not
    validate).  Only a staleness that can be shown is claimed, and a flag that is decoration
    must not fail a ``*/cached`` route that worked before it existed.

    What the flag means, exactly:

    * it fires on every ``last_synced``, including a sync that changed nothing;
    * a scan that started before the sync but completed after it is not flagged;
    * ``stale`` overrides a key of the same name in the stored result payload.
    """
    if not completed_at:
        return False
    try:
        _, get_source_or_none_if_unreadable = _source_readers()
        source = await get_source_or_none_if_unreadable(source_id)
        if source is None or not source.last_synced:
            return False
        return parse_utc_iso(source.last_synced) > parse_utc_iso(completed_at)
    except Exception as exc:
        logger.warning("source %s: stale check skipped (%s)", source_id, type(exc).__name__)
        return False


def _refuse_a_failed_scan(prefix: str, source_id: str, error: str):
    """HTTP 409 for a latest scan that failed (#17982), without echoing the reason.

    HTTP 200 with an error payload is what let a consumer that checks only the status
    code render a refused scan as "no duplicates".  The reason is logged and served by
    ``*/status/{task_id}``; it is not echoed here, because a task's exception text is
    not safe to return (CWE-209).
    """
    logger.warning("latest %s task failed for source %s: %s", prefix, source_id, error)
    raise HTTPException(
        status_code=409,
        detail={"status": "error", "message": "the latest scan failed; see the task status for its reason"},
    )


async def _stored_answer(source_id: str, payload: dict, completed_at: "str | None") -> dict:
    """The reply that serves a finished result from storage."""
    # #17982: a result older than the source's last sync is served, flagged, not hidden.
    stale = await predates_last_sync(source_id, completed_at)
    # The stored payload is spread FIRST: it carries the scan's own ``from_cache: False``, which
    # must not override what this reply is (#18030).
    return {**payload, "status": "success", "from_cache": True, "completed_at": completed_at, "stale": stale}


async def latest_run_fields(prefix: str) -> dict:
    """``latest_run`` for the latest task under *prefix*, with the id of one still going; else empty."""
    from utils.celery_task_status import LatestTaskUnreadable, get_latest_task_status

    try:
        status = await get_latest_task_status(prefix)
    except LatestTaskUnreadable:  # logged there
        return {}
    state = (status or {}).get("status")
    if state in ("pending", "running"):
        return {"latest_run": "running", "latest_task_id": status.get("task_id")}
    return {"latest_run": "failed"} if state == "failed" else {}


async def kept_answer(source_id: str, section: "AnalysisSection") -> "dict | None":
    """The reply for the kept result of *section*, or None when there is none.

    A result that cannot be shown answers ``no_data`` with its ``reason``: ``too_large`` or ``unreadable``.
    """
    from utils.last_analysis_results import LastResultUnreadable, last_analysis_result

    try:
        stored = await last_analysis_result(section, source_id)
    except LastResultUnreadable:  # logged there
        return {"status": "no_data", "reason": "unreadable"}
    if stored is None:
        return None
    if stored.result is None:
        return {"status": "no_data", "reason": "too_large"}
    return await _stored_answer(source_id, stored.result, stored.completed_at)


async def last_finished_answer(prefix: str, source_id: str, section: "AnalysisSection") -> "dict | None":
    """:func:`kept_answer` for a scoped *prefix* whose latest task has no result to give (#20491).

    ``latest_run`` says that a newer run is still going, or that it failed. None when there is
    neither a kept result nor a going run, so the caller answers from the task alone.
    """
    answer = await kept_answer(source_id, section)
    if answer and answer.get("reason") == "unreadable":
        return answer
    run = await latest_run_fields(prefix)
    if answer is None:
        return {"status": "no_data", **run} if run.get("latest_run") == "running" else None
    return {**answer, **run}


async def cached_task_result(prefix: str, source_id: str, section: "AnalysisSection | None" = None) -> dict:
    """The ``*/cached`` response for ONE source, or ``no_data`` (#17758).

    The three analytics ``*/cached`` endpoints had byte-identical nine-line
    bodies, and that is *how* one leak became three: the scoping fix had to be
    applied in three places and was applied in none. There is one body now, so
    the next correction to it reaches every endpoint instead of the one whose
    symptom was reported.

    With *section*, the last finished result is served while a newer run has none, and an answer
    without data says when a run is going or why the kept result cannot be shown (#20491).
    """
    from utils.celery_task_status import get_latest_task_result

    scoped = source_scoped_prefix(prefix, source_id)
    cached = await get_latest_task_result(scoped)
    if cached and cached.get("result"):
        return await _stored_answer(source_id, cached["result"], cached.get("completed_at"))
    kept = await last_finished_answer(scoped, source_id, section) if section else None
    if kept and kept.get("reason") != "unreadable":
        return kept
    if cached and cached.get("error"):
        _refuse_a_failed_scan(prefix, source_id, cached["error"])
    return kept or {"status": "no_data"}
