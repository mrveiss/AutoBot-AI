# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Response of the fact projection repair (``api/knowledge_projection_repair.py``)."""

from typing import List, Literal

from pydantic import BaseModel


class ProjectionRepairResponse(BaseModel):
    """What a rebuild restored, and what it cannot restore from stored rows (#24338)."""

    status: Literal["success", "incomplete"]
    rebuilt: int
    failed: int
    counters: Literal["consistent", "corrected", "unchecked"]
    not_rebuilt: List[Literal["category_membership", "access_lists"]]
