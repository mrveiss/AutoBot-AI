# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Project capability grants, and the project a contact belongs to (#15767).

Revision ID: 20270101_150
Revises: 20270101_149
Create Date: 2027-01-01 00:00:00.000000

``llc_contacts.project_id`` is nullable and not backfilled: a card with no project is outside every grant.

Chain: descends from ``20270101_149``. A single head is required, so the parent of the earlier of the two is set to
the then-newest revision when this branch lands.

Downgrade drops the grants and each contact's project.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

from migrations.guards import has_column, has_index, has_table

revision: str = "20270101_150"
down_revision: Union[str, None] = "20270101_149"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_GRANTS = "llc_project_grants"


def _create_grants() -> None:
    op.create_table(
        "llc_project_grants",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("company_id", UUID(as_uuid=True), nullable=False),
        sa.Column(
            "project_id", UUID(as_uuid=True), sa.ForeignKey("llc_projects.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("holder_type", sa.String(16), nullable=False),
        sa.Column("holder_user_id", UUID(as_uuid=True), nullable=True),
        sa.Column("holder_agent_id", UUID(as_uuid=True), nullable=True),
        sa.Column("capability", sa.String(64), nullable=False),
        sa.Column("granted_by_user_id", UUID(as_uuid=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "(holder_type = 'user' AND holder_user_id IS NOT NULL AND holder_agent_id IS NULL) OR "
            "(holder_type = 'agent' AND holder_agent_id IS NOT NULL AND holder_user_id IS NULL)",
            name="ck_llc_project_grants_one_holder",
        ),
    )


def _create_indexes() -> None:
    for name, column in (("company_id", "company_id"), ("project_id", "project_id")):
        index = f"ix_{_GRANTS}_{name}"
        if not has_index(_GRANTS, index):
            op.create_index(index, _GRANTS, [column])
    for holder_type in ("user", "agent"):
        index = f"uq_{_GRANTS}_{holder_type}"
        if not has_index(_GRANTS, index):
            op.create_index(
                index,
                _GRANTS,
                ["project_id", f"holder_{holder_type}_id", "capability"],
                unique=True,
                postgresql_where=sa.text(f"holder_type = '{holder_type}' AND revoked_at IS NULL"),
            )


def upgrade() -> None:
    if not has_table(_GRANTS):
        _create_grants()
    _create_indexes()
    if not has_column("llc_contacts", "project_id"):
        op.add_column(
            "llc_contacts",
            sa.Column(
                "project_id", UUID(as_uuid=True), sa.ForeignKey("llc_projects.id", ondelete="SET NULL"), nullable=True
            ),
        )
    if not has_index("llc_contacts", "ix_llc_contacts_project_id"):
        op.create_index("ix_llc_contacts_project_id", "llc_contacts", ["project_id"])


def downgrade() -> None:
    if has_column("llc_contacts", "project_id"):
        op.drop_column("llc_contacts", "project_id")
    if has_table(_GRANTS):
        op.drop_table(_GRANTS)
