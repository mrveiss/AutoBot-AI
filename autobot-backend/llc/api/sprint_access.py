# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which portfolios, programs and sprints a request may reach."""

from __future__ import annotations

import uuid
from typing import Any, Literal, Optional

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from llc.models.sprint import LLCSprint


async def load_in_org(
    session: AsyncSession,
    model: Any,
    row_id: uuid.UUID,
    org_id: object,
    name: str,
    *,
    lock: Optional[Literal["keep", "delete"]] = None,
) -> Any:
    """The *model* row; 404 unless it belongs to the caller's org (IDOR guard, #10148).

    *lock* holds until the transaction ends (#12695): with ``keep`` nobody can delete the row, so a child can be
    added to it; with ``delete`` nobody can add a child either. A row of another org is never locked.
    """
    stmt = select(model).where(model.id == row_id, model.company_id == org_id)
    if lock == "keep":
        stmt = stmt.with_for_update(read=True, key_share=True)
    elif lock == "delete":
        stmt = stmt.with_for_update()
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row is None or str(row.company_id) != str(org_id):
        raise HTTPException(status_code=404, detail=f"{name} not found")
    return row


async def require_sprint_in_org(session: AsyncSession, sprint_id: uuid.UUID, org_id: object) -> None:
    """404 unless the sprint belongs to the caller's org (IDOR guard, #10148)."""
    await load_in_org(session, LLCSprint, sprint_id, org_id, "Sprint")
