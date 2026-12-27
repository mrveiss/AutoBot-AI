# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``audit_chain_anchors`` can hold an accepted set of audit chain findings (#23983).

One nullable column, ``acceptance``: the sealed content of a row of kind ``acceptance``. The SLM's
``migrations/add_audit_chain_anchors_acceptance.py`` adds the same column to its database.

``NO DATA REWRITE``: the column has no default; no stored row is read or changed. The guard's triggers
(revision 141) still take an added anchor of this kind and still refuse to change or remove one.

**Forward-only.** ``downgrade()`` is a no-op: see its docstring.

Chain: descends from ``20261227_141``. A single head is required, so this one is re-parented if another
revision lands first.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

from migrations.guards import has_column, has_table

revision: str = "20261227_142"
down_revision: Union[str, None] = "20261227_141"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add the column where the anchors table exists, which revision 122 ensures."""
    if has_table("audit_chain_anchors") and not has_column("audit_chain_anchors", "acceptance"):
        op.add_column("audit_chain_anchors", sa.Column("acceptance", JSONB(), nullable=True))


def downgrade() -> None:
    """No-op, on purpose: rolling back must not drop the record of what was accepted, and by whom (#17038).

    Code of revision 141 runs unchanged beside the column.
    """
