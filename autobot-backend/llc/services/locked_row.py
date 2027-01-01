# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The row a write is about to change: read under lock, or inserted if nobody has yet (#14847).

For a value with a unique key that is "set", whether or not it exists. Two things can go wrong
between reading and writing it, and both are handled here:

* the row exists and someone else is changing it: the caller's ``read_locked`` takes
  ``FOR UPDATE`` and re-reads the values (``populate_existing``), so the second writer waits and
  then writes from what is stored;
* the row does not exist and someone else inserts it first: the insert runs in a SAVEPOINT, so the
  unique index's refusal rolls back only the insert, and the winner's row is read and returned.
  Without that, an idempotent ``PUT`` sent twice ends in a 500.

A savepoint rather than dialect-specific ``ON CONFLICT``: the same code covers PostgreSQL and the
SQLite used under test.
"""

from __future__ import annotations

from typing import Awaitable, Callable, Optional, TypeVar

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from .company_os.errors import CompanyOsError

RowT = TypeVar("RowT")


async def locked_row_or_new(
    session: AsyncSession,
    read_locked: Callable[[], Awaitable[Optional[RowT]]],
    new_row: Callable[[], RowT],
) -> tuple[RowT, bool]:
    """``(row, created)``. ``created`` is what happened, not an inference from the row's values."""
    row = await read_locked()
    if row is not None:
        return row, False
    try:
        async with session.begin_nested():
            row = new_row()
            session.add(row)
            await session.flush()
        return row, True
    except IntegrityError as exc:
        row = await read_locked()
        if row is None:
            # Refused, and no row of this key is visible to the caller: not a lost race.
            raise CompanyOsError("the value could not be recorded") from exc
        return row, False
