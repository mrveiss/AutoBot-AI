# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A key whose delete could not look for its main-backend copy: never read that copy again (#23199).

Lives beside ``models/database.py`` (pinned at its file-size ceiling); registered through
``services/database._EXTRA_MODELS``. The row is added in the SAME transaction as the delete, so it commits
with it or not at all. It holds the key NAME and the deleting admin only, never a value. Nothing deletes the
possible copy itself (#17038): a human approves forgetting it through the approvals queue, and this row is
what keeps the copy unreadable until then.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, String

from models.database import Base


def _now() -> datetime:
    return datetime.now(timezone.utc)


class BackendCopyTombstone(Base):
    """A deleted secret whose possible main-backend copy ``retrieve_secret`` must never serve."""

    __tablename__ = "slm_backend_copy_tombstones"

    key = Column(String(255), primary_key=True)  # the deleted secret's name
    actor = Column(String(255), nullable=True)  # the admin whose delete wrote it
    created_at = Column(DateTime(timezone=True), default=_now, nullable=False)
