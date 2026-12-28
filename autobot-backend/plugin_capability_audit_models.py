# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Response models for the plugin capability audit log (Issue #9049, #18809)."""

from typing import List

from pydantic import BaseModel


class CapabilityAuditEntry(BaseModel):
    """Single capability audit log entry.

    Issue #9049.
    """

    timestamp: str
    plugin_name: str
    capability: str
    granted: bool
    operation: str
    metadata: str


class CapabilityAuditLogResponse(BaseModel):
    """GET /plugins/audit response: the entries plus how many were returned (#18809)."""

    entries: List[CapabilityAuditEntry]
    total: int
