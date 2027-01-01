# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A unique index over pending approvals that old duplicate rows cannot fail (#23552, #17038).

The one home for revisions ``20261225_139``, ``20261228_142``, ``20270101_144`` and ``20270101_145``. Rows
already duplicated are left exactly as they are: the index then covers only rows created after the newest surplus
one, so an upgrade always completes and the predicate stays the same size however many there are.
"""

from datetime import datetime, timezone

import sqlalchemy as sa
from alembic import op

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

_TABLE = "approvals"


def pending_where(value: str, field: str = "action") -> str:
    return f"status = 'pending' AND context ->> '{field}' = '{value}'"


def _surplus(bind, where: str, keys: tuple[str, ...]) -> tuple[int, datetime | None]:
    """How many pending rows follow the oldest of their key, and the newest ``created_at`` among them."""
    partition = ", ".join(keys)
    query = (
        f"SELECT count(*), max(created_at) FROM (SELECT created_at, row_number() "  # nosec B608  # constants only
        f"OVER (PARTITION BY {partition} ORDER BY created_at, id) AS position "
        f"FROM {_TABLE} WHERE {where}) AS ranked WHERE position > 1"
    )
    count, newest = bind.execute(sa.text(query)).one()
    return count, newest


def timestamp_literal(value: datetime) -> str:
    """A constant of the column's own type: comparing across the two types is only STABLE, so no index takes it.

    ``created_at`` is ``TIMESTAMP`` where revision 006 made the table and ``TIMESTAMPTZ`` where the model did; the
    driver returns a naive or an aware value to match. An aware one is written in UTC with its offset, so it does
    not depend on the session time zone; a naive one has no zone to depend on.
    """
    kind = "TIMESTAMP"
    if value.tzinfo is not None:
        kind, value = "TIMESTAMPTZ", value.astimezone(timezone.utc)
    return f"{kind} '{value.isoformat(sep=' ', timespec='microseconds')}'"


def create_over_duplicates(bind, index: str, value: str, keys: tuple[str, ...], field: str = "action") -> None:
    """*value* is what ``context[field]`` of the covered rows holds: the action, or how a kind names itself."""
    where = pending_where(value, field)
    count, newest = _surplus(bind, where, keys)
    if count:
        logger.warning("%s: %d already-duplicated pending proposal(s); older rows stay outside it", index, count)
        where = f"{where} AND created_at > {timestamp_literal(newest)}"
    columns = [sa.text(key) for key in keys]
    op.create_index(index, _TABLE, columns, unique=True, postgresql_where=sa.text(where))
