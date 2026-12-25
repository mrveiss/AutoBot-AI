# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One PENDING proposal per duplicated-secret group and per stale-category-id batch (#23552, #17038).

Both proposers read for a standing proposal and then create one, so two concurrent requests (or two workers'
start-up sweeps) can both create. A secret group is keyed by ``group_digest``; a category batch by ``category_id``
and a hash of its id list (a category may hold several pending batches, and the list is too long to index).

The hash is ``jsonb_hash_extended``: built in and IMMUTABLE, where ``md5`` errors on a FIPS server and ``sha256``
needs ``convert_to``, which is only STABLE. It is 64 bits. A collision would need two different pending id lists of
ONE category to hash alike (about 1 in 2**64 per pair, over server-made ids); the loser would read as "already
proposed" and be filed by a later sweep once the winner is decided. Nothing is deleted by a collision.

Chain: descends from ``20261222_138``, so the chain keeps a single head.

``NO DATA REWRITE``: rows that are already duplicated are left exactly as they are. An index with surplus rows only
covers rows created after the newest of them, so the upgrade cannot fail on them and the predicate stays the same
size however many there are (``pg_index`` rows cannot spill to TOAST). The consequence: every older pending row,
duplicated or not, sits outside the index. The proposers' read still refuses those targets, and two new concurrent
inserts are still stopped by the index.
"""

from datetime import datetime, timezone
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from autobot_shared.logging_manager import get_logger
from migrations.guards import has_index, has_table

logger = get_logger(__name__)

revision: str = "20261225_139"
down_revision: Union[str, None] = "20261222_138"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = "approvals"
#: ``(index, action, key expressions)``.
_INDEXES = (
    (
        "uq_approvals_pending_secret_duplicate_cleanup",  # pragma: allowlist secret
        "secret_duplicate_cleanup",  # pragma: allowlist secret
        ("(context ->> 'group_digest')",),
    ),
    (
        "uq_approvals_pending_category_stale_ids",
        "category_stale_ids_drop",
        ("(context ->> 'category_id')", "(jsonb_hash_extended(context -> 'fact_ids', 0))"),
    ),
)


def _where(action: str) -> str:
    return f"status = 'pending' AND context ->> 'action' = '{action}'"


def _surplus(bind, where: str, keys: tuple[str, ...]) -> tuple[int, datetime | None]:
    """How many pending rows follow the oldest of their key, and the newest ``created_at`` among them."""
    partition = ", ".join(keys)
    query = (
        f"SELECT count(*), max(created_at) FROM (SELECT created_at, row_number() "  # nosec B608
        f"OVER (PARTITION BY {partition} ORDER BY created_at, id) AS position "
        f"FROM {_TABLE} WHERE {where}) AS ranked WHERE position > 1"
    )
    count, newest = bind.execute(sa.text(query)).one()
    return count, newest


def _timestamp_literal(value: datetime) -> str:
    """A constant of the column's own type: comparing across the two types is only STABLE, so no index takes it.

    ``created_at`` is ``TIMESTAMP`` where revision 006 made the table and ``TIMESTAMPTZ`` where the model did; the
    driver returns a naive or an aware value to match. An aware one is written in UTC with its offset, so it does
    not depend on the session time zone; a naive one has no zone to depend on.
    """
    kind = "TIMESTAMP"
    if value.tzinfo is not None:
        kind, value = "TIMESTAMPTZ", value.astimezone(timezone.utc)
    return f"{kind} '{value.isoformat(sep=' ', timespec='microseconds')}'"


def _create(bind, index: str, action: str, keys: tuple[str, ...]) -> None:
    where = _where(action)
    count, newest = _surplus(bind, where, keys)
    if count:
        logger.warning("%s: %d already-duplicated pending proposal(s); older rows stay outside it", index, count)
        where = f"{where} AND created_at > {_timestamp_literal(newest)}"
    columns = [sa.text(key) for key in keys]
    op.create_index(index, _TABLE, columns, unique=True, postgresql_where=sa.text(where))


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql" or not has_table(_TABLE):
        return
    # No insert may land between counting the duplicates and building the index; reads are not blocked.
    bind.execute(sa.text(f"LOCK TABLE {_TABLE} IN SHARE MODE"))
    for index, action, keys in _INDEXES:
        if not has_index(_TABLE, index):
            _create(bind, index, action, keys)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    for index, _action, _keys in _INDEXES:
        if has_index(_TABLE, index):
            op.drop_index(index, table_name=_TABLE)
