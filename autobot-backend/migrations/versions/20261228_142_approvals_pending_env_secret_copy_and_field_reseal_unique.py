# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One PENDING proposal to remove stored secret copies, and one to re-seal field values (#23716, #20744, #17038).

Both propose routes read for an open proposal and then create one, so two requests can both create. Each proposal
covers everything it is about and carries a ``scope`` marker with one value, so a partial unique index on that marker
admits one pending row per action and makes the second insert fail; the proposer then answers with the winner.

Chain: descends from ``20261226_140``. A single head is required, so this one is re-parented if another revision
lands first.

``NO DATA REWRITE``: rows that are already duplicated are left exactly as they are, and nothing is deleted. An index
with surplus rows only covers rows created after the newest of them, so the upgrade cannot fail on them
(``migrations.pending_unique``, as in ``20261225_139``). The older rows sit outside the index; the proposers' read
still sees them, and two new concurrent inserts are still stopped.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from migrations.guards import has_index, has_table
from migrations.pending_unique import create_over_duplicates

revision: str = "20261228_142"
down_revision: Union[str, None] = "20261226_140"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = "approvals"
#: ``(index, action)``.
_INDEXES = (
    ("uq_approvals_pending_env_secret_copy_removal", "env_secret_copy_removal"),  # pragma: allowlist secret
    ("uq_approvals_pending_field_seal_reseal", "field_seal_reseal"),
)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql" or not has_table(_TABLE):
        return
    # No insert may land between counting the duplicates and building the index; reads are not blocked.
    bind.execute(sa.text(f"LOCK TABLE {_TABLE} IN SHARE MODE"))
    for index, action in _INDEXES:
        if not has_index(_TABLE, index):
            create_over_duplicates(bind, index, action, ("(context ->> 'scope')",))


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    for index, _action in _INDEXES:
        if has_index(_TABLE, index):
            op.drop_index(index, table_name=_TABLE)
