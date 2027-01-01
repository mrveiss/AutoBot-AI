# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One rule for a listing that was not read to its end: the run that asked for it is not a success (#24245).

A connector goes on with what it did read, and says so with :func:`listing_cut_short`. ``AbstractConnector.sync``
collects that around ``detect_changes`` as errors of the run. The run then ends ``partial``, so ``last_sync_at``
and the checkpoint stay, and the next run asks for the same span again. Outside a run, such as for a list on a
setup screen, the line in the log is all there is.

What counts as a whole answer is decided here for every connector: HTTP 200 alone does not (:func:`page_fault`,
:func:`record_of`), and neither does a listing that says there is more and does not say where, or names a page
it gave before (:func:`read_by_cursor`).
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from contextvars import ContextVar
from json import JSONDecodeError
from typing import Any, Awaitable, Callable, Dict, Iterator, List, Mapping, Tuple

#: Asks for one page: the cursor of that page (None for the first) -> the answer.
_Ask = Callable[[Any], Awaitable[Mapping[str, Any]]]
#: (body, cursor of this page) -> cursor of the next page; None: this was the last; "": more, but not where.
_Following = Callable[[Mapping[str, Any], Any], Any]

_GAPS: ContextVar[List[str] | None] = ContextVar("connector_listing_gaps", default=None)
_PASSED_OVER: ContextVar[List[str] | None] = ContextVar("connector_listing_passed_over", default=None)
#: The requests of the run's listing that used up their attempts.
_USED_UP: ContextVar[List[int] | None] = ContextVar("connector_listing_used_up", default=None)
#: How often each later request of that listing is tried. A server that is down would else hold up the run for each.
_ATTEMPTS_AFTER_ONE_USED_UP = 2


@contextmanager
def noting_listing_gaps(passed_over: List[str] | None = None) -> Iterator[List[str]]:
    """Inside the block, every listing that is cut short adds one line to the list the block receives.

    What :func:`listing_passes_over` names goes to *passed_over*, which is no gap.
    """
    gaps: List[str] = []
    gap_token, over_token, used_token = _GAPS.set(gaps), _PASSED_OVER.set(passed_over), _USED_UP.set([])
    try:
        yield gaps
    finally:
        _USED_UP.reset(used_token)
        _PASSED_OVER.reset(over_token)
        _GAPS.reset(gap_token)


def listing_cut_short(logger: logging.Logger, what: str) -> None:
    """Say that a listing ends before its end. *what* goes into the run's result: no text of a caught exception."""
    message = "listing not read to its end: %s" % what
    logger.error("Connector %s", message)
    gaps = _GAPS.get()
    if gaps is not None:
        gaps.append(message)


def listing_passes_over(logger: logging.Logger, what: str) -> None:
    """Name a part of a listing that may be closed to this connector on purpose: a warning of the run, no gap (#24391).

    A connector may list again for each source it reads, so outside the run's own listing it is a debug line only.
    """
    message = "listing passes over %s" % what
    passed_over = _PASSED_OVER.get()
    logger.log(logging.DEBUG if passed_over is None else logging.WARNING, "Connector %s", message)
    if passed_over is not None:
        passed_over.append(message)


async def listing_answer(connector: Any, ask: Callable[[], Awaitable[Dict[str, Any]]]) -> Mapping[str, Any]:
    """The answer to one request of a listing, tried again as ``fetch_with_retry`` does.

    When it cannot be had, the status of the failure is the answer. So the caller has a gap for this one project,
    space or channel, and the run goes on to the next ones instead of ending before them (#24245).
    """
    used_up = _USED_UP.get()
    attempts = {"max_attempts": _ATTEMPTS_AFTER_ONE_USED_UP} if used_up else {}
    try:
        return await connector.fetch_with_retry(ask, **attempts)
    except Exception as exc:
        status = getattr(exc, "status_code", 0)
        if connector.should_retry(exc):
            if used_up is not None:
                used_up.append(status)
        elif not isinstance(exc, (TimeoutError, JSONDecodeError)):
            raise
        connector.logger.warning("A request of a listing failed for good: %s", type(exc).__name__)
        return {"status_code": status}


def page_fault(result: Mapping[str, Any], holds: str = "") -> str:
    """Why an answer is not a page that can be used; empty when it is one.

    An answer that is not JSON (``body_text``) is no page. With *holds*, the body must be an object that has a
    list under that name: an empty list says that there is nothing, an object without one says nothing.
    """
    status = "HTTP %s" % result.get("status_code")
    if result.get("status_code") != 200:
        return status
    if "body_text" in result:
        return "%s, not JSON" % status
    body = result.get("body")
    if holds and not (isinstance(body, dict) and isinstance(body.get(holds), list)):
        return "%s without a list of %s" % (status, holds)
    return ""


def page_was_read(logger: logging.Logger, result: Mapping[str, Any], what: str) -> bool:
    """Whether a request for one page of *what* gave a page; when not, the listing is noted as cut short."""
    fault = page_fault(result)
    if fault:
        listing_cut_short(logger, "%s (%s)" % (what, fault))
    return not fault


def record_of(result: Mapping[str, Any], *fields: str) -> Dict[str, Any] | None:
    """The record an answer holds; None unless it is HTTP 200 and each of *fields* is there.

    A name such as ``version.when`` is a field of a field. A field that is null is not there, one that is
    empty is: a page without text is a page. With ``?`` at the end, null will do, but the field must be named:
    an issue may have no description, and an answer that does not speak of one is a part of an issue.
    """
    body = result.get("body")
    if result.get("status_code") != 200 or not isinstance(body, dict):
        return None
    for field in fields:
        value: Any = body
        for name in field.rstrip("?").split("."):
            if not isinstance(value, dict) or name not in value:
                return None
            value = value[name]
        if value is None and not field.endswith("?"):
            return None
    return body


async def read_by_cursor(ask: _Ask, holds: str, following: _Following) -> Tuple[List[Any], str]:
    """Every item under *holds*, page after page, and why they are not all; that is empty when they are.

    What was read before the fault is returned with it, and the caller decides: a listing goes on with it and
    notes the gap, a text that would replace a stored one is not taken.
    """
    items: List[Any] = []
    cursor, seen, before = None, set(), None
    while True:
        result = await ask(cursor)
        if fault := page_fault(result, holds):
            return items, fault
        body = result["body"]
        if body[holds] and body[holds] == before:
            return items, "a page repeats the one before it"
        items.extend(body[holds])
        cursor, before = following(body, cursor), body[holds]
        if cursor is None:
            return items, ""
        if cursor == "":
            return items, "there is more, and no next page is named"
        if cursor in seen:
            return items, "a next page is named again"
        seen.add(cursor)


async def list_by_cursor(logger: logging.Logger, what: str, ask: _Ask, holds: str, following: _Following) -> List[Any]:
    """:func:`read_by_cursor` for a listing: a fault is noted as a gap, and what was read is returned."""
    items, fault = await read_by_cursor(ask, holds, following)
    if fault:
        listing_cut_short(logger, "%s (%s)" % (what, fault))
    return items
