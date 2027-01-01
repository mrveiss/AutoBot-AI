# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A capability held inside one project and nowhere else (#15767)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Optional

import sqlalchemy as sa
from sqlalchemy import CheckConstraint, ForeignKey, Index, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from user_management.models.base import Base


def _active(holder_type: str) -> sa.TextClause:
    return text(f"holder_type = '{holder_type}' AND revoked_at IS NULL")


class LLCProjectGrant(Base):
    """One capability for one person or agent on one project. Revoking stamps the row; it is not deleted."""

    __tablename__ = "llc_project_grants"
    __table_args__ = (
        CheckConstraint(
            "(holder_type = 'user' AND holder_user_id IS NOT NULL AND holder_agent_id IS NULL) OR "
            "(holder_type = 'agent' AND holder_agent_id IS NOT NULL AND holder_user_id IS NULL)",
            name="ck_llc_project_grants_one_holder",
        ),
        Index(
            "uq_llc_project_grants_user",
            "project_id",
            "holder_user_id",
            "capability",
            unique=True,
            postgresql_where=_active("user"),
            sqlite_where=_active("user"),
        ),
        Index(
            "uq_llc_project_grants_agent",
            "project_id",
            "holder_agent_id",
            "capability",
            unique=True,
            postgresql_where=_active("agent"),
            sqlite_where=_active("agent"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    company_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    project_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("llc_projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    holder_type: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    holder_user_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)
    holder_agent_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)
    capability: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    granted_by_user_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(sa.DateTime(timezone=True), nullable=True)

    @property
    def holder_id(self) -> Optional[uuid.UUID]:
        return self.holder_user_id if self.holder_type == "user" else self.holder_agent_id
