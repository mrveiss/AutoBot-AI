# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One PENDING proposal per duplicated-secret group and per stale-category-id batch (#23552, #17038).

Both proposers read for a standing proposal and then create one, so two concurrent requests (or two workers'
start-up sweeps) can both create. A secret group is keyed by ``group_digest``; a category batch by ``category_id``
and a hash of its id list (a category may hold several pending batches, and the list is too long to index).

Chain: descends from ``20261222_138``, so the chain keeps a single head.

``NO DATA REWRITE``: rows that are already duplicated are left exactly as they are. The oldest of each set stays
under the index, which keeps refusing another pending one; the surplus rows are named out of its predicate, so the
upgrade cannot fail on them and no approval is deleted or decided by it.
"""

import uuid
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
        ("(context ->> 'category_id')", "(md5(context ->> 'fact_ids'))"),
    ),
)


def _where(action: str) -> str:
    return f"status = 'pending' AND context ->> 'action' = '{action}'"


def _surplus_ids(bind, where: str, keys: tuple[str, ...]) -> list[uuid.UUID]:
    """Every pending row after the oldest of its key: what a unique index could not be built over."""
    partition = ", ".join(keys)
    query = (
        f"SELECT id FROM (SELECT id, row_number() OVER (PARTITION BY {partition} "  # nosec B608  # constants
        f"ORDER BY created_at, id) AS position FROM {_TABLE} WHERE {where}) AS ranked WHERE position > 1"
    )
    return [uuid.UUID(str(value)) for value in bind.execute(sa.text(query)).scalars().all()]


def _create(bind, index: str, action: str, keys: tuple[str, ...]) -> None:
    where = _where(action)
    surplus = _surplus_ids(bind, where, keys)
    if surplus:
        logger.warning("%s: %d already-duplicated pending proposal(s) stay outside the index", index, len(surplus))
    predicate = where + "".join(f" AND id <> '{row_id}'" for row_id in surplus)
    columns = [sa.text(key) for key in keys]
    op.create_index(index, _TABLE, columns, unique=True, postgresql_where=sa.text(predicate))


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
