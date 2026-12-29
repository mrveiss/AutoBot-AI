# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a delete in the company hierarchy must check, in the delete's own transaction (#12695).

A portfolio, program or goal is deleted only when nothing is below it. The caller locks the row first
(:func:`load_in_org` with ``lock="delete"``, or :func:`lock_row`) and counts after that. PostgreSQL's
foreign-key check takes a share lock on the parent row, so a child that is being added either commits before
the count and is seen, or waits for the delete and is then refused by the foreign key. It is never lost or
left without a parent.

A sprint may be deleted with items in it: :func:`release_sprints` takes them out of it.

The same holds for a company and what is written into it: :func:`keep_company` (#24103).
"""

from __future__ import annotations

import uuid
from typing import Any, Literal, Optional, Sequence

from fastapi import HTTPException, status
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from llc.company_scope import belongs_to_company
from llc.models.board import LLCBoard
from llc.models.sprint import LLCSprint
from llc.models.work_item import LLCWorkItem
from user_management.models.organization import Organization

#: The stable refusal code a page matches on; the text beside it is English.
NOT_EMPTY_CODE = "not_empty"


async def lock_row(session: AsyncSession, model: Any, row_id: uuid.UUID) -> Any:
    """The *model* row, locked until the transaction ends; None when it does not exist."""
    return (await session.execute(select(model).where(model.id == row_id).with_for_update())).scalar_one_or_none()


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
    if not belongs_to_company(row, org_id):
        raise HTTPException(status_code=404, detail=f"{name} not found")
    return row


async def keep_company(session: AsyncSession, company_id: uuid.UUID) -> None:
    """Let nobody delete the company until this transaction ends; 404 when it is deleted already.

    For a write that a deletion has to see and that no foreign key ties to the company, such as a contact: it is
    committed before the deletion removes the contacts, or it finds the company gone. Writers do not wait for each
    other.
    """
    live = select(Organization.id).where(Organization.id == company_id, Organization.deleted_at.is_(None))
    if await session.scalar(live.with_for_update(read=True, key_share=True)) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Company not found")


def refuse_not_empty(children: str, count: int) -> None:
    """409 when *count* is not zero, saying what is still inside (``{"programs": 2}``) and how many."""
    if count:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": NOT_EMPTY_CODE,
                "message": f"Still contains {children}: {count}",
                "contains": {children: count},
            },
        )


async def require_empty(session: AsyncSession, children: str, parent_column: Any, parent_id: uuid.UUID) -> None:
    """409 while a row still names *parent_id* in *parent_column*. Call it once the parent is locked."""
    counted = await session.execute(select(func.count()).where(parent_column == parent_id))
    refuse_not_empty(children, int(counted.scalar_one()))


async def release_sprints(session: AsyncSession, sprint_ids: Sequence[uuid.UUID]) -> None:
    """Clear the sprint from the work items and boards that name it, before the sprints are deleted.

    ``llc_boards.sprint_id`` has no foreign key, so without this a board keeps the id of a sprint that is gone.
    The sprints are locked first: a board that is being created for one is committed, and released, before this goes on.
    """
    await session.execute(select(LLCSprint.id).where(LLCSprint.id.in_(sprint_ids)).with_for_update())
    # Each table is named in its own update(): the append-only guard on approval rows (#17043) reads the name.
    for release in (
        update(LLCWorkItem).where(LLCWorkItem.sprint_id.in_(sprint_ids)),
        update(LLCBoard).where(LLCBoard.sprint_id.in_(sprint_ids)),
    ):
        await session.execute(release.values(sprint_id=None).execution_options(synchronize_session=False))


async def release_project_boards(session: AsyncSession, project_id: uuid.UUID) -> None:
    """Clear the project from the boards that name it, before the project is deleted.

    ``llc_boards.project_id`` has no foreign key either. The caller has locked the project (:func:`lock_row`).
    """
    await session.execute(
        update(LLCBoard)
        .where(LLCBoard.project_id == project_id)
        .values(project_id=None)
        .execution_options(synchronize_session=False)
    )
