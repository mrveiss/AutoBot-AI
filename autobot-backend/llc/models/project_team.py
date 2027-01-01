# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Who is on a project: people and agents (#15766).

A row says that a holder is a member, and nothing about reporting. Every member reports to the project's manager and
the manager to its lead, both named on ``llc_projects``, so the lines are derived and never stored per member: adding
a member places them without a second write that could be missed. Line management stays in ``llc_reporting_lines``
and is read live.
"""

import uuid
from typing import Optional

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from user_management.models.base import Base

from .reporting_line import HOLDER_TYPE_LENGTH

_ONE_HOLDER = (
    "(holder_type = 'user' AND holder_user_id IS NOT NULL AND holder_agent_id IS NULL) OR "
    "(holder_type = 'agent' AND holder_agent_id IS NOT NULL AND holder_user_id IS NULL)"
)


class LLCProjectMember(Base):
    """One person or agent on one project."""

    __tablename__ = "llc_project_members"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # On the row, so every query pins the company without a join.
    company_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    project_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("llc_projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    holder_type: Mapped[str] = mapped_column(sa.String(HOLDER_TYPE_LENGTH), nullable=False)
    holder_user_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)
    holder_agent_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)
    added_by_user_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)

    # One membership per holder and project, per discriminator: NULLs are distinct to a plain unique constraint.
    __table_args__ = (
        sa.CheckConstraint(_ONE_HOLDER, name="ck_llc_project_members_one_holder"),
        sa.Index(
            "uq_llc_project_members_user",
            "project_id",
            "holder_user_id",
            unique=True,
            postgresql_where=sa.text("holder_type = 'user'"),
            sqlite_where=sa.text("holder_type = 'user'"),
        ),
        sa.Index(
            "uq_llc_project_members_agent",
            "project_id",
            "holder_agent_id",
            unique=True,
            postgresql_where=sa.text("holder_type = 'agent'"),
            sqlite_where=sa.text("holder_type = 'agent'"),
        ),
    )

    @property
    def holder_id(self) -> Optional[uuid.UUID]:
        """The column ``holder_type`` names; ``None`` for a type that names neither."""
        return {"user": self.holder_user_id, "agent": self.holder_agent_id}.get(self.holder_type)


__all__ = ["LLCProjectMember"]
