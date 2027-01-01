# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What ``POST /code-source/notify`` accepts (#21873)."""

from typing import List

from fastapi import HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.database import Role

#: A full git object id (SHA-1 or SHA-256), as git prints it. Not an abbreviation: a node's version is
#: compared with it character for character, so a short id would mark every node outdated.
_FULL_COMMIT_ID = r"^([0-9a-f]{40}|[0-9a-f]{64})$"


class CodeNotification(BaseModel):
    """Git commit notification from code-source."""

    node_id: str
    commit: str = Field(pattern=_FULL_COMMIT_ID)
    branch: str = "main"
    message: str | None = None
    is_code_source: bool = True
    # Phase 5 (#926): list of role dirs that changed (empty = all roles)
    changed_roles: List[str] = []


async def reject_unknown_roles(db: AsyncSession, roles: List[str]) -> None:
    """422 when *roles* names a role the SLM's role table does not hold."""
    if not roles:
        return
    known = set((await db.execute(select(Role.name).where(Role.name.in_(roles)))).scalars().all())
    if set(roles) - known:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "changed_roles names an unknown role")
