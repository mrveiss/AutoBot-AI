# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Database mark that makes the budget-refusal record's de-duplication atomic (#22521).

Revision ID: 20261222_137
Revises: 20261222_136
Create Date: 2026-12-22 00:00:02.000000

``NO DATA LOSS``: one new table with a unique key (company, agent node, remaining budget, TTL bucket); no
existing row is read, rewritten or backfilled. Guarded for a database that ``create_all`` already built.

Downgrade drops the table. Its rows are only de-duplication marks for activity rows that stay in
``llc_activity_log``; the worst effect of losing them is one repeated refusal row per open episode.

Chain: descends from ``20261222_136``. A single head is required, so this one is re-parented if another
revision lands first.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

from migrations.guards import has_table

revision: str = "20261222_137"
down_revision: Union[str, None] = "20261222_136"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = "llc_budget_refusal_marks"
_UNIQUE = "uq_llc_budget_refusal_marks_episode"


def upgrade() -> None:
    if has_table(_TABLE):
        return
    op.create_table(
        _TABLE,
        sa.Column("id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("company_id", UUID(as_uuid=True), nullable=False),
        sa.Column("node_id", UUID(as_uuid=True), nullable=False),
        sa.Column("remaining", sa.Text, nullable=False),
        sa.Column("bucket", sa.BigInteger, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("company_id", "node_id", "remaining", "bucket", name=_UNIQUE),
    )


def downgrade() -> None:
    if has_table(_TABLE):
        op.drop_table(_TABLE)
