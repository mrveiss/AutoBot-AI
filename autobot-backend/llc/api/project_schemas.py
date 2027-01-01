# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Request and response bodies of the project routes in ``sprints.py``."""

import uuid
from datetime import date, datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict

from ..models.enums import ProjectWorkStatus
from ._patch_body import PatchBody


class CodeSourceSummary(BaseModel):
    id: str
    repo: Optional[str] = None
    branch: Optional[str] = None
    clone_path: Optional[str] = None
    status: Optional[str] = None
    error_message: Optional[str] = None


class ProjectCreate(BaseModel):
    # No company_id: the tenant comes from the route/parent (#18846).
    program_id: Optional[uuid.UUID] = None
    goal_id: Optional[uuid.UUID] = None
    name: str
    description: Optional[str] = None
    lead_agent_id: Optional[uuid.UUID] = None
    lead_user_id: Optional[uuid.UUID] = None
    target_date: Optional[date] = None
    env: Optional[dict] = None
    auto_rollover: Optional[bool] = None


class ProjectUpdate(PatchBody):
    name: Optional[str] = None
    description: Optional[str] = None
    status: Optional[ProjectWorkStatus] = None
    lead_agent_id: Optional[uuid.UUID] = None
    lead_user_id: Optional[uuid.UUID] = None
    target_date: Optional[date] = None
    env: Optional[dict] = None
    auto_rollover: Optional[bool] = None


class ProjectResponse(BaseModel):
    id: uuid.UUID
    company_id: uuid.UUID
    program_id: Optional[uuid.UUID]
    goal_id: Optional[uuid.UUID]
    name: str
    description: Optional[str]
    status: str
    lead_agent_id: Optional[uuid.UUID]
    lead_user_id: Optional[uuid.UUID]
    target_date: Optional[date]
    auto_rollover: Optional[bool]
    created_at: datetime
    updated_at: datetime
    # Card enrichment (#10232) — populated by list endpoints; defaults on detail reads.
    open_work_item_count: int = 0
    active_sprint_name: Optional[str] = None
    # Company OS ↔ codebase-analytics link (#11129).
    code_source_id: Optional[str] = None
    code_source: Optional[CodeSourceSummary] = None
    # Archive→dispose lifecycle (#11129 P2).
    lifecycle_state: str = "active"
    archived_at: Optional[datetime] = None
    disposal_scheduled_at: Optional[datetime] = None
    disposal_approval_id: Optional[uuid.UUID] = None

    model_config = ConfigDict(from_attributes=True)
