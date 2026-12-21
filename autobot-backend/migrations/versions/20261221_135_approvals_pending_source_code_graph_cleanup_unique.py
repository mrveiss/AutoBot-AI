# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One PENDING code-graph cleanup proposal per deleted source (#23514, #17038).

The proposer reads for an open proposal and then creates one, so two source deletes can both create. A partial
unique index on the proposal's ``source_id`` makes the second insert fail; the proposer reads that failure as
"already proposed".

Chain: descends from ``20261220_134``. A single head is required, so this one is re-parented if another revision
lands first.

``NO DATA REWRITE``: this adds one partial index only. If a source already has several pending proposals an index
cannot be built over them, and the migration FAILS naming them. It does not skip and it does not delete (no agent
cleans data on its own, #17038): reject the extra pending proposals in the Approvals inbox, then upgrade again.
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
_INDEX = "uq_approvals_pending_source_code_graph_cleanup"
_WHERE = "status = 'pending' AND context ->> 'action' = 'source_code_graph_cleanup'"
_DUPLICATES = (
    "SELECT context ->> 'source_id' AS key, count(*) AS pending FROM approvals "
    "WHERE status = 'pending' AND context ->> 'action' = 'source_code_graph_cleanup' "
    "GROUP BY context ->> 'source_id' HAVING count(*) > 1 ORDER BY key LIMIT 20"
)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql" or not has_table(_TABLE) or has_index(_TABLE, _INDEX):
        return
    duplicates = bind.execute(sa.text(_DUPLICATES)).all()
    if duplicates:
        listed = ", ".join(f"{row.key} ({row.pending} pending)" for row in duplicates)
        raise RuntimeError(
            f"cannot create {_INDEX}: several pending code-graph cleanup proposals exist for one source "
            f"(first 20): {listed}. Nothing was changed. Reject the extra pending proposals in the "
            "Approvals inbox so each keeps one, then run the upgrade again."
        )
    op.create_index(
        _INDEX, _TABLE, [sa.text("(context ->> 'source_id')")], unique=True, postgresql_where=sa.text(_WHERE)
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql" and has_index(_TABLE, _INDEX):
        op.drop_index(_INDEX, table_name=_TABLE)
