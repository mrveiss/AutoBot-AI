# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One PENDING request to remove leftover transcriber audio (#23906, #17038).

Every backend worker proposes at startup, so two can both read "none pending" and both insert one. A partial unique
index is what makes the second insert fail; the proposer reads that failure as "already proposed".

Chain: descends from ``20261225_139``. A single head is required, so this one is re-parented if another revision
lands first.

``NO DATA REWRITE``: this adds one partial index only. No earlier release raises this request, so no duplicate can
exist; if one does, the index build fails and nothing is changed or deleted.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from migrations.guards import has_index, has_table

revision: str = "20261226_140"
down_revision: Union[str, None] = "20261225_139"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = "approvals"
_INDEX = "uq_approvals_pending_transcriber_leftover_audio"
_WHERE = "status = 'pending' AND context ->> 'action' = 'transcriber_leftover_audio_remove'"


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql" or not has_table(_TABLE) or has_index(_TABLE, _INDEX):
        return
    op.create_index(_INDEX, _TABLE, [sa.text("(context ->> 'action')")], unique=True, postgresql_where=sa.text(_WHERE))


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql" and has_index(_TABLE, _INDEX):
        op.drop_index(_INDEX, table_name=_TABLE)
