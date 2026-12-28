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

``NO DATA LOSS``: additive only: a text-array column defaulting to empty, so existing rows (run leases) are
filled with ``'{}'`` and nothing is rewritten. Idempotent (``has_column``). ``downgrade`` drops the column when
present, like 129 and 130.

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
    if has_table("llc_workspace_leases") and has_column("llc_workspace_leases", "holders"):
        op.drop_column("llc_workspace_leases", "holders")
