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
from autobot_shared.source_id import SOURCE_ID_PATTERN, require_source_id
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


def scoped_prefix(prefix: str, scope: "str | None", scope_name: str = "source_id") -> str:
    """A task-result prefix for ONE value of whatever dimension scopes it (#17758).

    Most callers scope by ``source_id``; ``code_intelligence``'s security score
    scopes by the required ``path`` it analyses. The dimension differs, the
    defect does not: one key per prefix means any ``*/cached`` endpoint serves
    whichever request ran last, whatever distinguishes those requests.

    Raising on a falsy scope is the point -- it makes the global key
    unconstructible, so the ``f"...{x}:" if x else PREFIX`` shape cannot come
    back through a new call site.
    """
    if not scope:
        raise ValueError(f"a task-result prefix requires a {scope_name} (#17758); refusing to build a global key")
    return f"{prefix}{scope_name}:{scope}:"


_ANALYSIS_SCOPE = re.compile(r"^root-[0-9a-f]{16}$")


def analysis_scope(root_path: str) -> str:
    """The code-index source id an analysed root is indexed under; the tool has no registered source (#20402)."""
    return "root-" + hashlib.md5(root_path.encode(), usedforsecurity=False).hexdigest()[:16]


def is_analysis_scope(source_id: str) -> bool:
    """Whether *source_id* is a root-derived analysis scope; registered sources are UUIDs and never match."""
    return bool(_ANALYSIS_SCOPE.fullmatch(source_id))


def source_scoped_prefix(prefix: str, source_id: "str | None") -> str:
    """The task-result prefix for ONE code source (#17758).

    ``{prefix}latest_task_id`` is a single key. Every ``*/cached`` endpoint
    reading it on a fixed prefix therefore serves whichever source scanned last,
    which is the cross-project leak #17758 reports -- and the matching
    ``*/analyze`` starter wrote it there, so scoping one side without the other
    just makes a scoped reader miss an unscoped writer.

    Both sides call this, so they cannot diverge. It **raises** on a falsy
    ``source_id`` rather than returning the unscoped prefix: the
    ``f"...{source_id}:" if source_id else PREFIX`` shape that appears elsewhere
    in this repo is the same leak with a narrower trigger, reappearing whenever
    the parameter is omitted.
    """
    # #17758: through `require_source_id`, so the SHAPE is checked and not only
    # the emptiness. `scoped_prefix` cannot apply this charset itself -- a `path`
    # dimension legitimately contains `/` and `:` -- so the source-specific
    # wrapper is where the source-specific rule belongs.
    return scoped_prefix(prefix, require_source_id(source_id, "task-result prefix"), "source_id")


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
        from api.codebase_analytics.source_storage import get_source_or_none_if_unreadable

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


async def _latest_run_state(prefix: str) -> "str | None":
    """``running`` or ``failed`` for the latest task under *prefix*; None when it says neither."""
    from utils.celery_task_status import LatestTaskUnreadable, get_latest_task_status

    try:
        status = await get_latest_task_status(prefix)
    except LatestTaskUnreadable:  # logged there
        return None
    state = (status or {}).get("status")
    if state in ("pending", "running"):
        return "running"
    return "failed" if state == "failed" else None


async def last_finished_answer(prefix: str, source_id: str, section: "AnalysisSection") -> "dict | None":
    """The kept result of *section* for a scoped *prefix* whose latest task has none to give (#20491).

    None when nothing is kept or the store cannot be read, so the caller answers from the task alone.
    ``latest_run`` says that a newer run is still going, or that it failed.
    """
    from utils.last_analysis_results import LastResultUnreadable, last_analysis_result

    try:
        stored = await last_analysis_result(section, source_id)
    except LastResultUnreadable:  # logged there
        return None
    if stored is None or stored.result is None:
        return None
    answer = await _stored_answer(source_id, stored.result, stored.completed_at)
    latest_run = await _latest_run_state(prefix)
    return {**answer, "latest_run": latest_run} if latest_run else answer


async def cached_task_result(prefix: str, source_id: str, section: "AnalysisSection | None" = None) -> dict:
    """The ``*/cached`` response for ONE source, or ``no_data`` (#17758).

    The three analytics ``*/cached`` endpoints had byte-identical nine-line
    bodies, and that is *how* one leak became three: the scoping fix had to be
    applied in three places and was applied in none. There is one body now, so
    the next correction to it reaches every endpoint instead of the one whose
    symptom was reported.

    With *section*, the last finished result is served while a newer run has none (#20491).
    """
    from utils.celery_task_status import get_latest_task_result

    scoped = source_scoped_prefix(prefix, source_id)
    cached = await get_latest_task_result(scoped)
    if cached and cached.get("result"):
        return await _stored_answer(source_id, cached["result"], cached.get("completed_at"))
    kept = await last_finished_answer(scoped, source_id, section) if section else None
    if kept:
        return kept
    if cached and cached.get("error"):
        _refuse_a_failed_scan(prefix, source_id, cached["error"])
    return {"status": "no_data"}
