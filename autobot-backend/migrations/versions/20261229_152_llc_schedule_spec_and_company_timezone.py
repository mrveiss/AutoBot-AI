# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A routine stores its schedule spec, and a company its default time zone (#18432).

Chain: descends from ``20261228_142``. A single head is required, so this one is re-parented if another
revision lands first.

``NO DATA REWRITE``: existing routines keep a NULL ``schedule_spec`` and their cron string, which the
scheduler goes on reading in UTC; existing companies get ``UTC``. The downgrade refuses while a routine
has a stored spec or a company a zone other than UTC, because dropping the column would delete it.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

from migrations.guards import has_column

revision: str = "20261229_152"
down_revision: Union[str, None] = "20261228_142"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

#: ``(table, column, count of rows the downgrade would lose something from)``.
_COLUMNS = (
    ("llc_routines", "schedule_spec", "SELECT count(*) FROM llc_routines WHERE schedule_spec IS NOT NULL"),
    ("organizations", "timezone", "SELECT count(*) FROM organizations WHERE timezone <> 'UTC'"),
)


def upgrade() -> None:
    if not has_column("llc_routines", "schedule_spec"):
        op.add_column("llc_routines", sa.Column("schedule_spec", JSONB, nullable=True))
    if not has_column("organizations", "timezone"):
        op.add_column("organizations", sa.Column("timezone", sa.String(64), nullable=False, server_default="UTC"))


def downgrade() -> None:
    present = [entry for entry in _COLUMNS if has_column(entry[0], entry[1])]
    # Every check before any drop, so a refusal leaves both columns in place.
    for table, column, losing in present:
        stored = op.get_bind().execute(sa.text(losing)).scalar()
        if stored:
            raise RuntimeError(f"{stored} row(s) of {table} have a stored {column}; downgrading would delete it")
    for table, column, _ in present:
        op.drop_column(table, column)
