# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Schemas for the admin view of conversation files that wait for removal (#20234, #24033)."""

from __future__ import annotations

from pydantic import BaseModel


class StuckConversationFile(BaseModel):
    """A deleted file whose removal was refused so often that it is no longer proposed."""

    file_id: str
    file_size: int | None = None
    failed_attempts: int
    last_reason: str | None = None


class ConversationFileCleanupStatus(BaseModel):
    """Counts and sizes in bytes; the figures on files of gone chats are null when the chats cannot be looked up."""

    pending_cleanup_files: int
    pending_cleanup_bytes: int
    stuck_cleanup_files: int
    stuck_cleanup_bytes: int
    stuck_cleanup: list[StuckConversationFile]
    gone_chat_files: int | None
    gone_chat_bytes: int | None
