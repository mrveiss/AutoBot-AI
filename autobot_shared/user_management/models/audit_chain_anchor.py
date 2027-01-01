# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``audit_chain_anchors``: where the audit hash chain starts (#17219).

One ``genesis`` row, written by the first chained insert (never by the migration, so rows
that old code wrote between the migration and the restart are counted too). It records how
many ``audit_logs`` rows predate the chain: those rows are *pre-chain*, identified by
``chain_seq IS NULL``, never rewritten and never reported as faults. A ``reanchor`` row is
the shape a future approved purge would write (#17038); none is written today. A ``guard`` row
puts the triggers of ``autobot_shared/audit_chain_guard.py`` into effect (#22004): it names the last
chained row at that moment, and from then on the database refuses to change or remove any anchor. An
``acceptance`` row records findings an administrator accepted through an approval (#23983); its ``seq``
counts the acceptances, and the head at that moment is in ``acceptance``.
"""

from datetime import datetime

from sqlalchemy import JSON, BigInteger, DateTime, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from autobot_shared.user_management.models.base import Base

GENESIS_KIND = "genesis"
REANCHOR_KIND = "reanchor"
GUARD_KIND = "guard"
ACCEPTANCE_KIND = "acceptance"


class AuditChainAnchor(Base):
    """A point of the chain (where it is verified from, since when it is guarded), or an accepted set of findings.

    ``created_at`` / ``updated_at`` come from ``Base``.
    """

    __tablename__ = "audit_chain_anchors"

    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    hash: Mapped[str] = mapped_column(String(64), nullable=False)
    mac: Mapped[str] = mapped_column(String(64), nullable=False)
    key_id: Mapped[str] = mapped_column(String(32), nullable=False)
    pre_chain_count: Mapped[int] = mapped_column(BigInteger, nullable=False)
    pre_chain_max_created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: The sealed content of an ``acceptance`` row (#23983); NULL on every other kind.
    acceptance: Mapped[dict | None] = mapped_column(
        JSON(none_as_null=True).with_variant(JSONB(none_as_null=True), "postgresql"), nullable=True
    )
