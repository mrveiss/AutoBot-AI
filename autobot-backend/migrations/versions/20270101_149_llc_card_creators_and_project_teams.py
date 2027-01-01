# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Card creators (#15764) and project teams (#15766).

Revision ID: 20270101_149
Revises: 20261228_142
Create Date: 2027-01-01 00:00:00.000000

``NO DATA LOSS``: nullable columns without a default (a catalogue change, no table rewrite) and one new table. No
existing row is read for a backfill: who made an existing card was never recorded, so it stays NULL. The one scan,
validating the manager check, runs after the other changes are committed and does not block reads or writes.
Every step is guarded, so a database ``create_all`` already built, or a re-run after that commit, passes.

Downgrade drops the table and the columns, with the teams and creators recorded in them.

Chain: descends from ``20261228_142``, the newest revision on main when written. A single head is required, so the
parent is set to the then-newest revision when this branch lands.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

from migrations.guards import has_column, has_index, has_table

revision: str = "20270101_149"
down_revision: Union[str, None] = "20261228_142"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_MEMBERS = "llc_project_members"
_MANAGER_CHECK = "ck_llc_projects_one_manager"
_ONE_HOLDER = (
    "(holder_type = 'user' AND holder_user_id IS NOT NULL AND holder_agent_id IS NULL) OR "
    "(holder_type = 'agent' AND holder_agent_id IS NOT NULL AND holder_user_id IS NULL)"
)


def _has_manager_check() -> bool:
    checks = sa.inspect(op.get_bind()).get_check_constraints("llc_projects")
    return _MANAGER_CHECK in {check["name"] for check in checks}


def _add_creator_columns() -> None:
    if not has_column("llc_contacts", "created_by_user_id"):
        op.add_column("llc_contacts", sa.Column("created_by_user_id", UUID(as_uuid=True), nullable=True))
    if not has_column("llc_contacts", "created_by_agent_id"):
        op.add_column("llc_contacts", sa.Column("created_by_agent_id", UUID(as_uuid=True), nullable=True))
    if not has_column("agent_org_nodes", "created_by_user_id"):
        op.add_column("agent_org_nodes", sa.Column("created_by_user_id", UUID(as_uuid=True), nullable=True))


def _create_members() -> None:
    if not has_table(_MEMBERS):
        op.create_table(
            "llc_project_members",
            sa.Column("id", UUID(as_uuid=True), primary_key=True),
            sa.Column("company_id", UUID(as_uuid=True), nullable=False),
            sa.Column(
                "project_id",
                UUID(as_uuid=True),
                sa.ForeignKey("llc_projects.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("holder_type", sa.String(16), nullable=False),
            sa.Column("holder_user_id", UUID(as_uuid=True), nullable=True),
            sa.Column("holder_agent_id", UUID(as_uuid=True), nullable=True),
            sa.Column("added_by_user_id", UUID(as_uuid=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
            sa.CheckConstraint(_ONE_HOLDER, name="ck_llc_project_members_one_holder"),
        )
    for column in ("company_id", "project_id"):
        if not has_index(_MEMBERS, f"ix_{_MEMBERS}_{column}"):
            op.create_index(f"ix_{_MEMBERS}_{column}", _MEMBERS, [column])
    for holder in ("user", "agent"):
        name = f"uq_{_MEMBERS}_{holder}"
        if not has_index(_MEMBERS, name):
            where = sa.text(f"holder_type = '{holder}'")
            columns = ["project_id", f"holder_{holder}_id"]
            op.create_index(name, _MEMBERS, columns, unique=True, postgresql_where=where)


def upgrade() -> None:
    _add_creator_columns()
    _create_members()
    if not has_column("llc_projects", "manager_user_id"):
        op.add_column("llc_projects", sa.Column("manager_user_id", UUID(as_uuid=True), nullable=True))
    if not has_column("llc_projects", "manager_agent_id"):
        op.add_column("llc_projects", sa.Column("manager_agent_id", UUID(as_uuid=True), nullable=True))
    if not _has_manager_check():
        # NOT VALID takes the exclusive lock without scanning the table.
        op.execute(
            f"ALTER TABLE llc_projects ADD CONSTRAINT {_MANAGER_CHECK} "
            "CHECK (manager_user_id IS NULL OR manager_agent_id IS NULL) NOT VALID"
        )
    # The block commits first, releasing that lock; VALIDATE then scans beside reads and writes.
    with op.get_context().autocommit_block():
        op.execute(f"ALTER TABLE llc_projects VALIDATE CONSTRAINT {_MANAGER_CHECK}")


def downgrade() -> None:
    if has_table(_MEMBERS):
        op.drop_table(_MEMBERS)
    if has_column("llc_projects", "manager_user_id"):
        op.execute(f"ALTER TABLE llc_projects DROP CONSTRAINT IF EXISTS {_MANAGER_CHECK}")
        op.drop_column("llc_projects", "manager_user_id")
    if has_column("llc_projects", "manager_agent_id"):
        op.drop_column("llc_projects", "manager_agent_id")
    if has_column("agent_org_nodes", "created_by_user_id"):
        op.drop_column("agent_org_nodes", "created_by_user_id")
    if has_column("llc_contacts", "created_by_agent_id"):
        op.drop_column("llc_contacts", "created_by_agent_id")
    if has_column("llc_contacts", "created_by_user_id"):
        op.drop_column("llc_contacts", "created_by_user_id")
