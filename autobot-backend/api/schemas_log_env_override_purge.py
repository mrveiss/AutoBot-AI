# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Response models for ``api/admin_log_env_override_purge.py`` (#23456). Names and counts only, never line text."""

from pydantic import BaseModel


class FileCount(BaseModel):
    name: str
    matches: int


class ScanResponse(BaseModel):
    files: list[FileCount]
    total_matches: int
    skipped: list[str]
    out_of_scope: list[str]


class PurgeRequestResponse(BaseModel):
    approval_id: str
    status: str
    action: str
