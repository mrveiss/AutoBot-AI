# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One mark per budget-exhaustion episode of one agent (#22521).

The unique key (company, agent node, remaining budget, TTL bucket) is what makes the refusal record's
de-duplication atomic: the mark is inserted ``ON CONFLICT DO NOTHING`` in the same savepoint as the
``budget.dispatch_refused`` activity row, so the row exists if and only if its mark does.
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
        sa.UniqueConstraint("company_id", "node_id", "remaining", "bucket", name="uq_llc_budget_refusal_marks_episode"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")
    )
    company_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    node_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    #: The remaining budget as text, so a changed amount is a new episode (exact, no float compare).
    remaining: Mapped[str] = mapped_column(sa.Text, nullable=False)
    #: ``floor(epoch seconds / dedup TTL)``: a long episode is restated once per TTL, as the Redis key was.
    bucket: Mapped[int] = mapped_column(sa.BigInteger, nullable=False)
