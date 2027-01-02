# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Response of the fact projection repair (``api/knowledge_projection_repair.py``)."""

from typing import List, Literal, Optional

from pydantic import BaseModel, Field


class ProjectionRepairRequest(BaseModel):
    """The number of facts without a Redis entry that the administrator confirms restoring."""

    confirm_restore: Optional[int] = Field(default=None, ge=0)


class ProjectionRepairResponse(BaseModel):
    """What a rebuild restored, and what it cannot restore from stored rows (#24338)."""

    status: Literal["success", "incomplete"]
    rebuilt: int
    failed: int
    counters: Literal["consistent", "corrected", "unchecked"]
    #: ``False`` when there was no vector store to ask: the vector counters were left as they are.
    vectors_checked: bool = True
    not_rebuilt: List[Literal["category_membership", "access_lists"]]
    #: Rows Redis holds no fact for, left alone until a request confirms this number.
    awaiting_confirmation: int = 0
