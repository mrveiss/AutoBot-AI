# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One mark per budget-exhaustion episode of one agent (#22521).

The unique key (company, agent node, remaining budget) is what makes the refusal record's de-duplication
atomic: the mark is inserted, or renewed once older than the dedup TTL, in the same savepoint as the
``budget.dispatch_refused`` activity row, so the row exists if and only if its mark was won.
"""

import uuid

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from user_management.models.base import Base


class LLCBudgetRefusalMark(Base):
    """The claim that an exhaustion episode already has its activity row."""

    __tablename__ = "llc_budget_refusal_marks"
    __table_args__ = (
        sa.UniqueConstraint("company_id", "node_id", "remaining", name="uq_llc_budget_refusal_marks_episode"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")
    )
    company_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    node_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    #: The remaining budget as text, so a changed amount is a new episode (exact, no float compare).
    remaining: Mapped[str] = mapped_column(sa.Text, nullable=False)
    #: Epoch seconds of the episode's last activity row: a long episode is restated once per TTL.
    recorded_at: Mapped[int] = mapped_column(sa.BigInteger, nullable=False)
