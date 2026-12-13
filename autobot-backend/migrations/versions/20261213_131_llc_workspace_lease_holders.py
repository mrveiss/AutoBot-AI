# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Add ``llc_workspace_leases.holders``: who still uses a chat or terminal workspace (#23105).

Revision ID: 20261213_131
Revises: 20261208_130

A chat's workspace is used by up to three surfaces (agent terminal, user terminal, overseer), each on any
worker. The lease is released when the last one closes, so that count has to live on the lease, not in one
worker's memory: a close on worker B must never release a lease worker A still uses.

``NO DATA LOSS``: additive only. The column is a text array that defaults to empty, so existing rows (run
leases, which have no holders) are filled with ``'{}'`` and nothing is rewritten or deleted. Idempotent
(``has_column``) for a database built by ``create_all``. ``downgrade`` is a no-op: the column is ORM-owned.

Chain: descends from ``20261208_130`` (main's head). A single head is required, so this one is re-parented
whenever the revisions before it change.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

from migrations.guards import has_column, has_table

revision: str = "20261213_131"
down_revision: Union[str, None] = "20261208_130"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if not has_table("llc_workspace_leases"):
        return
    if not has_column("llc_workspace_leases", "holders"):
        op.add_column(
            "llc_workspace_leases",
            sa.Column("holders", ARRAY(sa.Text()), server_default=sa.text("'{}'::text[]"), nullable=False),
        )


def downgrade() -> None:
    # Deliberate no-op: the column is ORM-owned, and upgrade() skips it on a create_all-built database, so a drop
    # here would also destroy holders this revision never created.
    pass
