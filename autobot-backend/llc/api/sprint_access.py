# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which sprints a request may reach."""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from llc.models.sprint import LLCSprint
from llc.services.delete_guard import load_in_org


async def require_sprint_in_org(session: AsyncSession, sprint_id: uuid.UUID, org_id: object) -> None:
    """404 unless the sprint belongs to the caller's org (IDOR guard, #10148)."""
    await load_in_org(session, LLCSprint, sprint_id, org_id, "Sprint")
