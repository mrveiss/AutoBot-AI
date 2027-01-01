# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How large one vector-store write may be, and how long a run with much to write may take (#18055).

One write of 5,000 items was measured at over ten minutes, about 7 items a second, against a progress
window of 300 seconds. Both limits here follow from the slowest speed a run is sized for
(``AUTOBOT_INDEXING_MIN_WRITE_RATE``): a write is small enough to report well inside the window, and the
hard timeout grows with the number of items the run says it has to write. A write that stops reporting is
still killed by the progress watchdog.
"""

import asyncio
import math

from .indexing_executor import _SUBPROCESS_MIN_WRITE_RATE, _SUBPROCESS_PROGRESS_TIMEOUT

#: At the slowest rate, all writes in flight together take at most this fraction of the progress window.
CHUNK_WINDOW_SHARE = 3
#: Progress operation reported while a source's previous results are deleted.
REMOVING_OPERATION = "Removing previous results"
#: Progress operations whose ``total`` is a number of items the run has to put through the vector store.
WORK_OPERATIONS = frozenset({"Storing problems", "Writing to ChromaDB", "Generating embeddings", REMOVING_OPERATION})
#: The most that writing may add to the hard timeout.
_MAX_EXTENSION_SECONDS = 86400


def chunk_within_watchdog(configured: int, writers: int = 1) -> int:
    """``configured``, lowered so one write reports progress well inside the watchdog window.

    ``writers`` is how many writes run at once: the store takes them in turn, so each may wait for the others.
    """
    fits = _SUBPROCESS_PROGRESS_TIMEOUT * _SUBPROCESS_MIN_WRITE_RATE // (CHUNK_WINDOW_SHARE * writers)
    return max(1, min(configured, fits))


class RunDeadline:
    """A run's wall-clock limit: the hard timeout, plus the time the writes it has announced need."""

    def __init__(self, hard_seconds: float, timeout: asyncio.Timeout) -> None:
        self._hard, self._timeout = hard_seconds, timeout
        self._started = asyncio.get_running_loop().time()
        self._work: set[tuple] = set()

    @property
    def seconds(self) -> float:
        """The limit as it stands."""
        extension = math.ceil(sum(total for _, total in self._work) / _SUBPROCESS_MIN_WRITE_RATE)
        return self._hard + min(extension, _MAX_EXTENSION_SECONDS)

    def follow(self, task_data: dict) -> None:
        """Move the limit out when the task state announces writes not yet counted."""
        progress = task_data.get("progress") or {}
        work = (progress.get("operation"), progress.get("total"))
        if work[0] in WORK_OPERATIONS and isinstance(work[1], int) and work not in self._work:
            self._work.add(work)
            self._timeout.reschedule(self._started + self.seconds)
