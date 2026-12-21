# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One row per main-backend key copy an admin's save asked to delete (#23200).

Lives beside ``models/database.py`` (pinned at its file-size ceiling); registered through
``services/database._EXTRA_MODELS``. The row is added in the SAME transaction as the settings save, so a
save that fails leaves no row and deletes nothing. After the commit the external delete is attempted and the row
cleared; a failed attempt leaves the row, retried by ``services/pending_backend_copy_deletes``. It holds the
copy's id only, never a value. It is the paper trail of the user's own delete (#17038).
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, Integer, String

from models.database import Base


def _now() -> datetime:
    return datetime.now(timezone.utc)


class PendingBackendCopyDelete(Base):
    """A main-backend vault copy whose delete is committed with a save but not yet performed."""

    __tablename__ = "slm_pending_backend_copy_deletes"

    id = Column(Integer, primary_key=True, autoincrement=True)
    copy_id = Column(String(36), unique=True, nullable=False)  # the backend vault secret id (a UUID)
    provider_name = Column(String(255), nullable=False)  # the dropped provider, for the operator reading the row
    actor = Column(String(255), nullable=True)  # the admin whose save dropped it
    attempts = Column(Integer, nullable=False, default=0)
    last_error = Column(String(255), nullable=True)  # exception type name only, never a message
    created_at = Column(DateTime(timezone=True), default=_now, nullable=False)
    last_attempt_at = Column(DateTime(timezone=True), nullable=True)
