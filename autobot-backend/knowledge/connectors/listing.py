# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One rule for a listing that was not read to its end: the run that asked for it is not a success (#24245).

A connector goes on with what it did read, and says so with :func:`listing_cut_short`. ``AbstractConnector.sync``
collects that around ``detect_changes`` as errors of the run. The run then ends ``partial``, so ``last_sync_at``
and the checkpoint stay, and the next run asks for the same span again. Outside a run, such as for a list on a
setup screen, the line in the log is all there is.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Iterator, List, Mapping

_GAPS: ContextVar[List[str] | None] = ContextVar("connector_listing_gaps", default=None)


@contextmanager
def noting_listing_gaps() -> Iterator[List[str]]:
    """Inside the block, every listing that is cut short adds one line to the list the block receives."""
    gaps: List[str] = []
    token = _GAPS.set(gaps)
    try:
        yield gaps
    finally:
        _GAPS.reset(token)


def listing_cut_short(logger: logging.Logger, what: str) -> None:
    """Say that a listing ends before its end. *what* goes into the run's result: no text of a caught exception."""
    message = "listing not read to its end: %s" % what
    logger.error("Connector %s", message)
    gaps = _GAPS.get()
    if gaps is not None:
        gaps.append(message)


def page_was_read(logger: logging.Logger, result: Mapping[str, Any], what: str) -> bool:
    """Whether a request for one page of *what* gave a page; when not, the listing is noted as cut short.

    An answer that is not JSON (``body_text``) is no page either.
    """
    if result.get("status_code") == 200 and "body_text" not in result:
        return True
    listing_cut_short(logger, "%s (HTTP %s)" % (what, result.get("status_code")))
    return False
