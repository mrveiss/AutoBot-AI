# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The tools a process needs, and what a company pays for a tool (#14844, #14847).

Revision ID: 20270101_151
Revises: 20270101_150
Create Date: 2027-01-01 00:00:00.000000

``llc_processes.required_tools`` is nullable and not backfilled: NULL says nobody has declared the
tools, which is not the same as an empty list. The cost columns of ``llc_company_tools`` are all
NULL until someone records a price; amount, currency and period are set together.

Chain: descends from ``20270101_150``. A single head is required, so the parent of the earliest of
the stacked revisions is set to the then-newest revision when this branch lands.

Downgrade drops the declarations and the recorded prices.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

from migrations.guards import has_column

revision: str = "20270101_151"
down_revision: Union[str, None] = "20270101_150"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TOOLS = "llc_company_tools"
_CHECK = "ck_llc_company_tools_cost_complete"


def _cost_columns() -> list[sa.Column]:
    return [
        sa.Column("cost_amount", sa.Numeric(12, 2), nullable=True),
        sa.Column("cost_currency", sa.String(3), nullable=True),
        sa.Column("cost_period", sa.String(16), nullable=True),
        sa.Column("seats", sa.Integer(), nullable=True),
        sa.Column("renewal_date", sa.Date(), nullable=True),
    ]


def upgrade() -> None:
    if not has_column("llc_processes", "required_tools"):
        op.add_column("llc_processes", sa.Column("required_tools", JSONB, nullable=True))
    if has_column(_TOOLS, "cost_amount"):
        return
    for column in _cost_columns():
        op.add_column(_TOOLS, column)
    op.create_check_constraint(
        _CHECK,
        _TOOLS,
        "(cost_amount IS NULL AND cost_currency IS NULL AND cost_period IS NULL) OR "
        "(cost_amount IS NOT NULL AND cost_currency IS NOT NULL AND cost_period IS NOT NULL)",
    )


def downgrade() -> None:
    if has_column("llc_processes", "required_tools"):
        op.drop_column("llc_processes", "required_tools")
    if not has_column(_TOOLS, "cost_amount"):
        return
    # Dropping a column drops the constraint that names it.
    for column in _cost_columns():
        op.drop_column(_TOOLS, column.name)
