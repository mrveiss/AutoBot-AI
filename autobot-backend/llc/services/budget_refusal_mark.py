# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Atomic, database-backed de-duplication of the budget-refusal activity record (#22521).

The Redis claim in ``dispatch_gate`` stays as the cheap first filter, but it is not atomic with the row:
a claim that expires mid-write lets a second wake write a duplicate. This mark is the authority. It is
inserted ``ON CONFLICT DO NOTHING`` inside the same savepoint as the activity row, so two concurrent
wakes of one episode produce exactly one row, and a crash between the write and any Redis mark loses no
record: the row and its mark commit together or not at all.
"""

import time
import uuid
from typing import Any

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from llc.models.budget_refusal_mark import LLCBudgetRefusalMark as Mark

_EPISODE_COLUMNS = ["company_id", "node_id", "remaining", "bucket"]


def episode_bucket(ttl_seconds: int, now: float | None = None) -> int:
    """The TTL bucket an instant falls in; a long episode moves to a new bucket (a new row) once per TTL."""
    return int((time.time() if now is None else now) // ttl_seconds)


async def claim_refusal_episode(session: Any, company_id: Any, node_id: Any, remaining: Any, ttl_seconds: int) -> bool:
    """Insert the episode's mark in the caller's transaction; True when this caller won it.

    ``False`` means a committed or concurrent in-flight mark already covers the episode, so the caller must
    not write the activity row. Call it inside the same savepoint as that row.
    """
    insert = pg_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
    statement = (
        insert(Mark)
        .values(
            id=uuid.uuid4(),
            company_id=uuid.UUID(str(company_id)),
            node_id=uuid.UUID(str(node_id)),
            remaining=str(remaining),
            bucket=episode_bucket(ttl_seconds),
        )
        .on_conflict_do_nothing(index_elements=_EPISODE_COLUMNS)
    )
    result = await session.execute(statement)
    return result.rowcount == 1
