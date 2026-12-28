# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Permission system status schema."""

from pydantic import BaseModel, Field


class PermissionStatusResponse(BaseModel):
    enabled: bool
    mode: str
    approval_memory_enabled: bool
    approval_memory_ttl_days: int
    rules_file: str
    rules_count: dict
    extra_rules_error: str | None = Field(
        default=None,
        description="Set when the configured extra rules file could not be read: the kind of failure. "
        "While it is set, no command is approved by a rule or a mode.",
    )
