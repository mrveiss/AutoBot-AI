# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A resubmit that would make a second pending proposal for one target is a 409 that changes nothing (#23552)."""

import pytest
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.ext.compiler import compiles

from api import approval_gates
from api.schemas_approvals import ApprovalResubmitRequest
from models.approval import Approval, ApprovalComment, ApprovalStatus, ApprovalType, TaskApprovalLink

pytestmark = pytest.mark.asyncio

# Fixed: it is part of a parametrize id, and every xdist worker must collect the same ids.
_ADMIN = "7f0d3c52-6a1e-4b7e-9c55-2f8f0e1b2352"
_USER = {"id": _ADMIN, "username": "admin", "role": "admin"}


@compiles(JSONB, "sqlite")
def _jsonb_as_json(element, compiler, **kw):
    return "JSON"


@pytest.fixture
async def engine():
    eng = create_async_engine("sqlite+aiosqlite:///:memory:")  # canonical: ignore py-adhoc-db-engine
    async with eng.begin() as conn:
        for model in (Approval, ApprovalComment, TaskApprovalLink):
            await conn.run_sync(model.__table__.create)
    yield eng
    await eng.dispose()


def _proposal(status: ApprovalStatus, action: str, key: str, requested_by: str) -> Approval:
    return Approval(
        title=status.value,
        approval_type=ApprovalType.DESTRUCTIVE_ACTION.value,
        status=status.value,
        requested_by_agent=requested_by,
        context={"action": action, key: "same-target"},
    )


@pytest.mark.parametrize(
    "action, key, requested_by",
    [
        ("secret_duplicate_cleanup", "group_digest", f"secret-duplicate-resolution:{_ADMIN}"),
        ("connector_credential_strip", "connector_id", _ADMIN),  # a create_proposal_once kind
    ],
)
async def test_resubmitting_beside_a_pending_proposal_is_409_and_changes_neither(engine, action, key, requested_by):
    async with engine.begin() as conn:
        await conn.execute(
            text(
                f"CREATE UNIQUE INDEX uq_pending ON approvals (json_extract(context, '$.{key}')) "
                f"WHERE status = 'pending' AND json_extract(context, '$.action') = '{action}'"
            )
        )
    async with AsyncSession(engine, expire_on_commit=False) as db:
        first = _proposal(ApprovalStatus.REVISION_REQUESTED, action, key, requested_by)
        second = _proposal(ApprovalStatus.PENDING, action, key, requested_by)
        db.add_all([first, second])
        await db.commit()
        first_id, second_id = first.id, second.id

    async with AsyncSession(engine, expire_on_commit=False) as db:
        with pytest.raises(HTTPException) as refused:
            await approval_gates.resubmit(first_id, ApprovalResubmitRequest(description="again"), _USER, db)

    assert refused.value.status_code == 409
    assert refused.value.detail == "Another pending proposal already covers this target"
    async with AsyncSession(engine) as db:
        rows = {row.id: row for row in (await db.execute(select(Approval))).scalars().all()}
        assert (rows[first_id].status, rows[first_id].description) == (ApprovalStatus.REVISION_REQUESTED.value, None)
        assert (rows[second_id].status, rows[second_id].title) == (ApprovalStatus.PENDING.value, "pending")
        assert rows[second_id].context == {"action": action, key: "same-target"}
