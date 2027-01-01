# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How many of a run's rows reached the store (#24432).

The writers go on past a failed chunk or batch, so the rest of the run's work is kept; this counts what was lost,
and a run that lost anything does not end as completed (and so, #24434, does not become what is read).
"""

from collections.abc import Awaitable
from contextvars import ContextVar

from .index_fence import IndexLeaseLost

#: ``[offered, lost]`` of the current run; one list, shared by the tasks the run starts. None outside a run.
_TALLY: ContextVar[list[int] | None] = ContextVar("index_write_tally", default=None)


class RowsNotStored(Exception):
    """A write failed, so the store holds less than the run found. The message carries both numbers."""


def start_write_tally() -> None:
    """Count from zero for the run that starts in this context."""
    _TALLY.set([0, 0])


def record_write(offered: int, lost: int = 0) -> None:
    """*offered* rows were given to the store and *lost* of them did not reach it."""
    if (tally := _TALLY.get()) is not None:
        tally[0] += offered
        tally[1] += lost


def offered_rows() -> int:
    """Rows offered so far in this run."""
    tally = _TALLY.get()
    return tally[0] if tally else 0


async def tallied_write(count: int, write: Awaitable[None]) -> None:
    """Await the *write* of *count* rows and count it; a failure is counted and raised on."""
    try:
        await write
    except IndexLeaseLost:
        raise
    except Exception:
        record_write(count, count)
        raise
    record_write(count)


def require_every_row_stored() -> None:
    """Raise ``RowsNotStored`` when any of this run's rows was lost."""
    tally = _TALLY.get()
    if tally and tally[1]:
        found, lost = tally
        raise RowsNotStored(f"{lost} of {found} items could not be stored: {found} found, {found - lost} stored")
