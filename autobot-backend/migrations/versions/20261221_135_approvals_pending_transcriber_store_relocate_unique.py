# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One PENDING transcriber-store relocation proposal per old/new pair (#23526, #17038).

Every backend worker proposes at startup, so two can both read "no pending proposal" and both insert one. A partial
unique index on the pair is what makes the second insert fail; the proposer reads that failure as "already proposed"
and returns the winner.

Chain: descends from ``20261220_134``. A single head is required, so this one is re-parented if another revision
lands first.

``NO DATA REWRITE``: this adds one partial index only. If duplicate pending rows already exist an index cannot be
built over them, and the migration FAILS naming them. It does not skip and it does not delete (no agent cleans data
on its own, #17038): reject the extra pending proposals in the Approvals inbox, then run the upgrade again.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from migrations.guards import has_index, has_table

revision: str = "20261221_135"
down_revision: Union[str, None] = "20261220_134"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = "approvals"
_INDEX = "uq_approvals_pending_transcriber_store_relocate"
_WHERE = "status = 'pending' AND context ->> 'action' = 'transcriber_store_relocate'"
#: The same predicate as ``_WHERE``, written out: a fixed literal, never assembled from strings.
_DUPLICATES = (
    "SELECT context ->> 'old' AS old_store, context ->> 'new' AS new_store, count(*) AS pending FROM approvals "
    "WHERE status = 'pending' AND context ->> 'action' = 'transcriber_store_relocate' "
    "GROUP BY context ->> 'old', context ->> 'new' HAVING count(*) > 1 "
    "ORDER BY old_store, new_store LIMIT 20"
)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql" or not has_table(_TABLE) or has_index(_TABLE, _INDEX):
        return
    duplicates = bind.execute(sa.text(_DUPLICATES)).all()
    if duplicates:
        listed = ", ".join(f"{row.old_store} -> {row.new_store} ({row.pending} pending)" for row in duplicates)
        raise RuntimeError(
            f"cannot create {_INDEX}: several pending transcriber-store relocation proposals exist for one pair "
            f"(first 20): {listed}. Nothing was changed. Reject the extra pending proposals in the Approvals "
            "inbox so each keeps one, then run the upgrade again."
        )
    op.create_index(
        _INDEX,
        _TABLE,
        [sa.text("(context ->> 'old')"), sa.text("(context ->> 'new')")],
        unique=True,
        postgresql_where=sa.text(_WHERE),
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql" and has_index(_TABLE, _INDEX):
        op.drop_index(_INDEX, table_name=_TABLE)
