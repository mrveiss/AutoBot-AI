# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One PENDING log env-override purge proposal at a time (#23456, #17038).

The propose route reads for an open proposal and then creates one, so two requests can both create. A partial
unique index on the proposal's ``rotation`` marker (always ``manual``, so the index admits one pending row of this
action) is what makes the second insert fail; the proposer reads that failure as "already proposed".

Chain: descends from ``20261216_133``. A single head is required, so this one is re-parented if another revision
lands first.

``NO DATA REWRITE``: this adds one partial index only. If duplicate pending rows already exist an index cannot be
built over them, and the migration FAILS naming the count. It does not skip and it does not delete (no agent cleans
data on its own, #17038): reject the extra pending proposals in the Approvals inbox, then run the upgrade again.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from migrations.guards import has_index, has_table

revision: str = "20261220_134"
down_revision: Union[str, None] = "20261216_133"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = "approvals"
_INDEX = "uq_approvals_pending_log_env_override_purge"
_ACTION = "log_env_override_purge"
_WHERE = f"status = 'pending' AND context ->> 'action' = '{_ACTION}'"
_COUNT_SQL = (
    "SELECT count(*) FROM approvals WHERE status = 'pending' AND context ->> 'action' = 'log_env_override_purge'"
)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql" or not has_table(_TABLE) or has_index(_TABLE, _INDEX):
        return
    pending = bind.execute(sa.text(_COUNT_SQL)).scalar() or 0
    if pending > 1:
        raise RuntimeError(
            f"cannot create {_INDEX}: {pending} pending {_ACTION} proposals exist. Nothing was changed. "
            "Reject the extra pending proposals in the Approvals inbox so one remains, then run the upgrade again."
        )
    op.create_index(
        _INDEX, _TABLE, [sa.text("(context ->> 'rotation')")], unique=True, postgresql_where=sa.text(_WHERE)
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql" and has_index(_TABLE, _INDEX):
        op.drop_index(_INDEX, table_name=_TABLE)
