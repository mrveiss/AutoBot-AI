# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Removal outbox for a disposed project's code source (#22642).

Revision ID: 20261222_137
Revises: 20261221_136
Create Date: 2026-12-22 00:00:01.000000

``NO DATA LOSS``: one new table; no existing row is read, rewritten or backfilled. Guarded for a database
that ``create_all`` already built.

Downgrade drops the table only while it is empty: a pending row is an owed source removal, and dropping the
table would forget it. It refuses, naming the count, rather than lose it silently.

Chain: descends from ``20261221_136``. A single head is required, so this one is re-parented if another
revision lands first.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

from migrations.guards import has_table

revision: str = "20261222_137"
down_revision: Union[str, None] = "20261221_136"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = "llc_code_source_removals"


def upgrade() -> None:
    if has_table(_TABLE):
        return
    op.create_table(
        "llc_code_source_removals",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("project_id", UUID(as_uuid=True), nullable=False),
        sa.Column("company_id", UUID(as_uuid=True), nullable=False),
        sa.Column("code_source_id", sa.Text, nullable=False),
        sa.Column("attempts", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("last_error", sa.Text, nullable=True),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stuck_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index(f"ix_{_TABLE}_project_id", _TABLE, ["project_id"])
    op.create_index(f"ix_{_TABLE}_code_source_id", _TABLE, ["code_source_id"])


def downgrade() -> None:
    if not has_table(_TABLE):
        return
    bind = op.get_bind()
    # EXCLUSIVE blocks concurrent inserts until this transaction ends, so no entry can commit between
    # the count and the DROP and be discarded with the table.
    bind.execute(sa.text("LOCK TABLE llc_code_source_removals IN EXCLUSIVE MODE"))
    pending = bind.execute(sa.text("SELECT count(*) FROM llc_code_source_removals")).scalar()
    if pending:
        raise NotImplementedError(f"{pending} code-source removal(s) still pending in {_TABLE}; drain them first")
    op.drop_index(f"ix_{_TABLE}_code_source_id", table_name=_TABLE)
    op.drop_index(f"ix_{_TABLE}_project_id", table_name=_TABLE)
    op.drop_table(_TABLE)
