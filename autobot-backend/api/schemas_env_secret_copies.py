# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Response models for ``api/settings_env_copies.py`` (#23716). File and key names only, never a value."""

from pydantic import BaseModel


class StoredCopy(BaseModel):
    file: str
    key: str


class StoredCopiesResponse(BaseModel):
    copies: list[StoredCopy]
    scope: str


class CopyRemovalRequestResponse(BaseModel):
    approval_id: str
    status: str
    action: str
