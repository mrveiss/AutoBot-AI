# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What an administrator sees of a stored workflow secret: metadata only, never a value (#22627)."""

from pydantic import BaseModel


class WorkflowSecretAdminEntry(BaseModel):
    """One stored entry. ``owner_id`` is the recorded owner; ``workflow_id`` none means all workflows."""

    id: str
    name: str
    workflow_id: str | None = None
    owner_id: str | None = None
    active: bool
    expired: bool
    created_at: str | None = None
    updated_at: str | None = None
    expires_at: str | None = None
