# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Where the time of one large answer goes: reading the rows, working on them, encoding (#24627).

One line per request, at INFO from ``SLOW_ANSWER_SECONDS`` on and at DEBUG below it.
It holds times and a row count, no source and no path.
"""

from __future__ import annotations

import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator

from autobot_shared.env_utils import env_float_clamped
from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

SLOW_ANSWER_SECONDS = env_float_clamped("AUTOBOT_ANALYTICS_SLOW_ANSWER_SECONDS", 5.0, 0.0, 600.0)
_PARTS = ("read", "work", "encode")


class AnswerTiming:
    """The parts of one request's time."""

    def __init__(self) -> None:
        self.seconds = dict.fromkeys(_PARTS, 0.0)
        self.rows = 0

    def log(self, operation: str) -> None:
        level = logger.info if sum(self.seconds.values()) >= SLOW_ANSWER_SECONDS else logger.debug
        level(
            "%s: read %.3fs, work %.3fs, encode %.3fs, %d rows",
            operation,
            *(self.seconds[part] for part in _PARTS),
            self.rows,
        )


_TIMING: ContextVar[AnswerTiming | None] = ContextVar("codebase_answer_timing", default=None)


def start_timing() -> AnswerTiming:
    """A fresh timing for the request of this task."""
    timing = AnswerTiming()
    _TIMING.set(timing)
    return timing


@contextmanager
def timed(part: str) -> Iterator[None]:
    """Add the time of the block to *part* of the running request's timing, if it has one."""
    timing, began = _TIMING.get(), time.perf_counter()
    try:
        yield
    finally:
        if timing is not None:
            timing.seconds[part] += time.perf_counter() - began


def note_rows(count: int) -> None:
    """The number of stored rows the running request works on."""
    timing = _TIMING.get()
    if timing is not None:
        timing.rows = count
