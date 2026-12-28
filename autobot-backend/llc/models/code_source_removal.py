# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Removal outbox for a disposed project's code source (#22642).

One row per code source whose project the caller disposed. It is written in the same transaction as
the project delete, so a failed commit leaves no row, and it is removed only when the source is gone.
A failing entry is kept, retried, and after too many attempts marked stuck and proposed to a person.
"""

import uuid
from datetime import datetime
from typing import Optional

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from user_management.models.base import Base


class LLCCodeSourceRemoval(Base):
    """A code-source clone + index removal owed because its project was disposed."""

    __tablename__ = "llc_code_source_removals"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")
    )
    #: The disposed project's id. Not a foreign key: the row it names is gone by design.
    project_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    company_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    #: The source's id in the code-source store (a string there, not a UUID column).
    code_source_id: Mapped[str] = mapped_column(sa.Text, nullable=False, index=True)
    attempts: Mapped[int] = mapped_column(sa.Integer, nullable=False, server_default=sa.text("0"))
    last_error: Mapped[Optional[str]] = mapped_column(sa.Text, nullable=True)
    last_attempt_at: Mapped[Optional[datetime]] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    #: Set after too many failed attempts. A stuck entry is kept, skipped, counted and proposed; never deleted.
    stuck_at: Mapped[Optional[datetime]] = mapped_column(sa.DateTime(timezone=True), nullable=True)
