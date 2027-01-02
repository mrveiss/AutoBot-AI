# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Who gets a verdict on a waiting request, and whose uncompleted approvals are listed (#24664)."""

import uuid
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.ext.compiler import compiles

from api import approval_gates_approver
from api import approval_gates_outcomes as route
from autobot_shared.time_utils import now_utc
from models.approval import Approval, ApprovalComment, TaskApprovalLink
from services.approval_execution import NOT_DONE_REASON

pytestmark = pytest.mark.asyncio


@compiles(JSONB, "sqlite")
def _jsonb_as_json(element, compiler, **kw):
    return "JSON"


def _person(role: str = "admin", **over) -> dict:
    base = {"username": "alice", "role": role, "user_id": str(uuid.uuid4()), "iat": 1}
    return {**base, "auth_method": "jwt", "login_token": True, **over}


async def _verdict(monkeypatch, user, status="pending", visible=True):
    row = SimpleNamespace(id=uuid.uuid4(), status=status, context={"action": "probe"})
    service = SimpleNamespace(get_visible=AsyncMock(return_value=row if visible else None))
    monkeypatch.setattr(route, "ApprovalGateService", lambda _session: service)
    asked = AsyncMock(return_value="chat_gone")
    monkeypatch.setattr(route, "blocked_reason", asked)
    monkeypatch.setattr(approval_gates_approver, "action_needs_elevated_approver", lambda _action: True)
    answer = await route.approval_runnability(row.id, current_user=user, session=None)
    return answer.blocked_reason, asked


async def test_someone_who_may_approve_gets_the_code(monkeypatch):
    assert (await _verdict(monkeypatch, _person()))[0] == "chat_gone"


@pytest.mark.parametrize(
    "user, status",
    [(_person("user"), "pending"), (_person(service=True), "pending"), (_person(), "approved")],
    ids=["role", "not a person", "already decided"],
)
async def test_others_get_no_verdict_and_the_check_does_not_run(monkeypatch, user, status):
    code, asked = await _verdict(monkeypatch, user, status=status)
    assert code is None
    asked.assert_not_awaited()


async def test_a_request_the_caller_may_not_see_is_not_found(monkeypatch):
    with pytest.raises(HTTPException) as refusal:
        await _verdict(monkeypatch, _person(), visible=False)
    assert refusal.value.status_code == 404


def _row(title, *, status="approved", by="alice", age_days=0, said="boom", author="system"):
    approval = Approval(
        id=uuid.uuid4(),
        title=title,
        approval_type="destructive_action",
        status=status,
        decided_by_user=by,
        decided_at=now_utc() - timedelta(days=age_days),
        context={},
    )
    body = f"Post-approval action 'x' did not complete: {said}" if said else "All done"
    return approval, ApprovalComment(approval_id=approval.id, author="system", author_type=author, body=body)


async def test_the_list_is_the_callers_recent_uncompleted_approvals_newest_first():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")  # canonical: ignore py-adhoc-db-engine
    async with engine.begin() as conn:
        for model in (Approval, ApprovalComment, TaskApprovalLink):
            await conn.run_sync(model.__table__.create)
    rows = [
        _row("older", age_days=2),
        _row("newer", age_days=1, said=NOT_DONE_REASON),
        _row("still waiting", status="pending"),
        _row("someone else's", by="bob"),
        _row("completed", said=None),
        _row("a person's comment", author="human"),
        _row("too old", age_days=400),
    ]
    async with AsyncSession(engine, expire_on_commit=False) as session:
        for approval, comment in rows:
            session.add_all([approval, comment])
        await session.commit()
        listed = await route.list_failed_outcomes(current_user={"username": "alice"}, session=session)
    await engine.dispose()
    assert [(o.title, o.outcome) for o in listed] == [("newer", "incomplete"), ("older", "failed")]
