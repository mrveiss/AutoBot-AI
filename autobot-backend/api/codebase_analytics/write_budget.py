# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How large one vector-store write may be, and reads that report while they collect (#18055).

One write of 5,000 items was measured at over ten minutes, about 7 items a second, against a progress
window of 300 seconds. A write is therefore sized from the window and the slowest speed a run is planned
for (``AUTOBOT_INDEXING_MIN_WRITE_RATE``), so it reports well inside the window. The progress watchdog
ends a run that stops reporting; the hard timeout is only the absolute maximum of a run.
"""

from .indexing_executor import _SUBPROCESS_MIN_WRITE_RATE, _SUBPROCESS_PROGRESS_TIMEOUT

#: At the slowest rate, all writes in flight together take at most this fraction of the progress window.
CHUNK_WINDOW_SHARE = 3
#: Progress operations reported while a source's previous results are collected, then deleted.
COLLECTING_OPERATION = "Finding previous results"
REMOVING_OPERATION = "Removing previous results"


def chunk_within_watchdog(configured: int, writers: int = 1) -> int:
    """``configured``, lowered so one chunk of work reports progress well inside the watchdog window.

    ``writers`` is how many writes run at once: the store takes them in turn, so each may wait for the others.
    """
    fits = _SUBPROCESS_PROGRESS_TIMEOUT * _SUBPROCESS_MIN_WRITE_RATE // (CHUNK_WINDOW_SHARE * writers)
    return max(1, min(configured, fits))


def reporting_read(read, progress):
    """``read`` (a paged ``get``), reporting before each page so collecting many ids is never silent."""
    if progress is None:
        return read

    async def _read(**kwargs):
        found = kwargs.get("offset", 0)
        await progress(operation=COLLECTING_OPERATION, current=found, total=0, current_file="", phase="init")
        return await read(**kwargs)

    return _read
