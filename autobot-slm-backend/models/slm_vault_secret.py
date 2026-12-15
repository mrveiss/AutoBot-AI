# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One row per secret in the SLM's own vault (#22630).

Lives beside ``models/database.py`` rather than in it: that file is pinned at its file-size
ratchet ceiling. Registered on the same ``Base`` (see ``services/database._EXTRA_MODELS``), so
``Base.metadata.create_all`` creates the table on a fresh and on an existing database alike.

Nothing here is plaintext. ``sealed_value`` and ``wrapped_dek`` are the two envelope layers of
``autobot_shared.secrets_envelope`` (value under its own DEK, DEK under the SLM vault's KEK), and
both are bound to ``secret_id``, so a row copied onto another secret fails to open.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import JSON, Column, DateTime, Integer, String

from models.database import Base


def _now() -> datetime:
    return datetime.now(timezone.utc)


class SlmVaultSecret(Base):
    """A sealed secret in the SLM's own vault, addressed by its unique name."""

    __tablename__ = "slm_vault_secrets"

    id = Column(Integer, primary_key=True, autoincrement=True)
    secret_id = Column(String(36), unique=True, nullable=False)  # the AAD binding of both envelope layers
    name = Column(String(255), unique=True, nullable=False, index=True)  # = services.slm_vault.NAME_MAX_LENGTH
    secret_type = Column(String(32), nullable=False)
    category = Column(String(32), nullable=False, default="system")
    description = Column(String(255), nullable=True)
    sealed_value = Column(JSON, nullable=False)  # SealedSecret.to_dict()
    wrapped_dek = Column(JSON, nullable=False)  # WrappedDek.to_dict()
    created_at = Column(DateTime(timezone=True), default=_now)
    updated_at = Column(DateTime(timezone=True), default=_now, onupdate=_now)
