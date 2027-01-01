# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Response model for what a chat delete did to the chat's saved memory (#23894)."""

from pydantic import BaseModel


class MemoryCleanupResult(BaseModel):
    """What a chat delete did to each memory store."""

    verbatim_turns_deleted: int = 0
    verbatim_error: str | None = None
    past_questions_deleted: int = 0
    past_questions_error: str | None = None
    graph_facts_deleted: int = 0
    graph_facts_kept: int = 0
    graph_facts_error: str | None = None
