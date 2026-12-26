# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Transitions, their history, the resubmit lock and the scoped channel, over a real store (#17043)."""

import uuid
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.ext.compiler import compiles

from api import approval_gates
from autobot_shared.time_utils import now_utc
from models.approval import Approval, ApprovalComment, ApprovalStatus, TaskApprovalLink
from services.approval_gate_service import ApprovalGateService
from services.approval_lifecycle import (
    ApprovalTransitionRefused,
    claim_approval_transition,
    reopen_approval_for_review,
)
from services.approval_record_fields import payload_hash_of
from testkit.fake_async_session import FakeAsyncSession, FakeResult

pytestmark = pytest.mark.asyncio


@compiles(JSONB, "sqlite")
def _jsonb_as_json(element, compiler, **kw):
    return "JSON"


@pytest.fixture
async def engine(tmp_path):
    # A file, so two sessions hold two connections.
    eng = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/a.db")  # canonical: ignore py-adhoc-db-engine
    async with eng.begin() as conn:
        for model in (Approval, ApprovalComment, TaskApprovalLink):
            await conn.run_sync(model.__table__.create)
    with patch("events.bus.publish_event", AsyncMock()):
        yield eng
    await eng.dispose()


def _session(engine) -> AsyncSession:
    return AsyncSession(engine, expire_on_commit=False)


async def _stored(engine, status: ApprovalStatus, company_id: uuid.UUID | None = None, **columns) -> uuid.UUID:
    async with _session(engine) as session:
        row = Approval(title="t", approval_type="workflow_gate", status=status.value, company_id=company_id, **columns)
        session.add(row)
        await session.commit()
        return row.id


async def _history(engine) -> list[ApprovalComment]:
    async with _session(engine) as session:
        return list((await session.execute(select(ApprovalComment))).scalars().all())


async def test_a_resubmit_does_not_overwrite_a_decision_committed_after_the_row_was_loaded(engine) -> None:
    approval_id = await _stored(engine, ApprovalStatus.REVISION_REQUESTED)
    async with _session(engine) as resubmitter, _session(engine) as decider:
        service = ApprovalGateService(resubmitter)
        held = await service.get(approval_id)  # held: the session forgets a row nobody refers to, and reads it fresh
        await ApprovalGateService(decider).approve(approval_id, "bob", author_type="human")
        with pytest.raises(ApprovalTransitionRefused, match="status is approved"):
            await service.resubmit(approval_id, "again", actor="alice")
        assert held.status == ApprovalStatus.APPROVED.value
    async with _session(engine) as session:
        assert (await session.get(Approval, approval_id)).status == ApprovalStatus.APPROVED.value


async def test_a_resubmit_between_the_two_claim_updates_does_not_refuse_the_decision(engine) -> None:
    approval_id = await _stored(engine, ApprovalStatus.REVISION_REQUESTED)
    async with _session(engine) as decider, _session(engine) as resubmitter:
        service = ApprovalGateService(decider)
        held = await service.get(approval_id)  # held: the session forgets a row nobody refers to, and reads it fresh
        run, moved = decider.execute, []

        async def run_then_resubmit(statement, *args, **kwargs):
            result = await run(statement, *args, **kwargs)
            if statement.is_update and not moved:  # the "from pending" UPDATE, which matched nothing
                moved.append(True)
                # PostgreSQL holds no lock after an UPDATE that matched nothing; SQLite does until the commit.
                await decider.commit()
                await ApprovalGateService(resubmitter).resubmit(approval_id, actor="alice")
            return result

        with patch.object(decider, "execute", run_then_resubmit):
            await service.approve(approval_id, "bob", author_type="human")
        assert held.id == approval_id and moved
    async with _session(engine) as session:
        assert (await session.get(Approval, approval_id)).status == ApprovalStatus.APPROVED.value
    assert "Status pending -> approved by bob." in [c.body for c in await _history(engine)]


async def test_the_resubmit_check_sees_the_fresh_row(engine) -> None:
    approval_id = await _stored(engine, ApprovalStatus.REVISION_REQUESTED, requested_by_agent="first")
    seen = []
    async with _session(engine) as resubmitter, _session(engine) as other:
        service = ApprovalGateService(resubmitter)
        held = await service.get(approval_id)
        (await other.get(Approval, approval_id)).requested_by_agent = "second"
        await other.commit()
        with patch.object(resubmitter, "refresh", wraps=resubmitter.refresh) as refresh:
            await service.resubmit(approval_id, actor="second", check=lambda row: seen.append(row.requested_by_agent))
    assert seen == ["second"] == [held.requested_by_agent]
    # SQLite ignores FOR UPDATE, so the lock is asserted on the call.
    assert refresh.await_args_list[0].kwargs == {"with_for_update": True}


async def test_the_resubmit_route_checks_who_may_resubmit_on_the_fresh_row(engine) -> None:
    approval_id = await _stored(engine, ApprovalStatus.REVISION_REQUESTED, requested_by_agent="first")
    read = ApprovalGateService.get
    held = []  # keeps the row the route read: the session forgets one nobody refers to, and reads it fresh

    async def read_then_move(service, wanted):
        row = await read(service, wanted)
        held.append(row)
        if len(held) == 1:  # after the route's own read, before the service locks the row
            async with _session(engine) as other:
                (await other.get(Approval, wanted)).requested_by_agent = "second"
                await other.commit()
        return row

    body, caller = approval_gates.ApprovalResubmitRequest(), {"username": "first", "role": "admin"}
    async with _session(engine) as session:
        with patch.object(ApprovalGateService, "get", read_then_move), pytest.raises(HTTPException) as refused:
            await approval_gates.resubmit(approval_id, body, caller, session)
    assert refused.value.status_code == 403
    async with _session(engine) as session:
        assert (await session.get(Approval, approval_id)).status == ApprovalStatus.REVISION_REQUESTED.value


async def test_a_note_sorts_before_a_comment_stamped_at_the_same_time(engine) -> None:
    approval_id = await _stored(engine, ApprovalStatus.PENDING)
    stamp = now_utc()
    async with _session(engine) as session:
        for kind in ("human", "system"):
            row = ApprovalComment(approval_id=approval_id, author=kind, author_type=kind, body="b", created_at=stamp)
            session.add(row)
            await session.commit()
    async with _session(engine) as session:
        approval = await ApprovalGateService(session).get(approval_id)
    assert [c.author_type for c in approval.comments] == ["system", "human"]


async def test_each_transition_leaves_a_system_comment_that_survives_a_resubmit(engine) -> None:
    approval_id = await _stored(engine, ApprovalStatus.PENDING, description="old text", context={"note": "old"})
    async with _session(engine) as session:
        service = ApprovalGateService(session)
        await service.request_revision(approval_id, "bob", author_type="human")
        await service.resubmit(approval_id, "new text", {"note": "new"}, actor="alice")
        await service.approve(approval_id, "carol", author_type="human")
    history = await _history(engine)
    assert {(c.author, c.author_type) for c in history} == {("system", "system")}
    bodies = " | ".join(c.body for c in history)
    assert len(history) == 3
    assert "Status pending -> revision_requested by bob." in bodies
    assert "Status revision_requested -> pending by alice. Revision was requested by bob at " in bodies
    assert "Status pending -> approved by carol." in bodies
    assert payload_hash_of("old text") in bodies and payload_hash_of({"note": "old"}) in bodies
    assert "old text" not in bodies and "'old'" not in bodies


@pytest.mark.parametrize(
    "method, new_status", [("withdraw", ApprovalStatus.WITHDRAWN), ("expire_stale", ApprovalStatus.EXPIRED)]
)
async def test_withdrawal_and_expiry_are_recorded(engine, method, new_status) -> None:
    approval_id = await _stored(engine, ApprovalStatus.PENDING, expires_at=now_utc() - timedelta(days=1))
    async with _session(engine) as session:
        service = ApprovalGateService(session)
        await (service.withdraw(approval_id) if method == "withdraw" else service.expire_stale())
    assert [c.body for c in await _history(engine)] == [f"Status pending -> {new_status.value} by system."]


async def test_a_claim_stays_inside_its_scope(engine) -> None:
    company = uuid.uuid4()
    approval_id = await _stored(engine, ApprovalStatus.PENDING, company)
    async with _session(engine) as session:
        for scope, won in ((None, False), (uuid.uuid4(), False), (company, True)):
            claimed = await claim_approval_transition(
                session, approval_id, ApprovalStatus.REJECTED, "bob", scope=scope, unexpired_only=True
            )
            assert claimed is won, scope
        await session.commit()
    assert [c.body for c in await _history(engine)] == ["Status pending -> rejected by bob."]


@pytest.mark.parametrize(
    "start, new_status, won",
    [
        (ApprovalStatus.PENDING, ApprovalStatus.APPROVED, True),
        (ApprovalStatus.REVISION_REQUESTED, ApprovalStatus.APPROVED, True),
        (ApprovalStatus.REVISION_REQUESTED, ApprovalStatus.WITHDRAWN, False),
        (ApprovalStatus.APPROVED, ApprovalStatus.REJECTED, False),
    ],
)
async def test_a_claim_starts_only_from_an_allowed_status(engine, start, new_status, won) -> None:
    approval_id = await _stored(engine, start)
    async with _session(engine) as session:
        claimed = await claim_approval_transition(
            session, approval_id, new_status, "bob", scope=None, unexpired_only=True
        )
        await session.commit()
    assert claimed is won
    expected = [f"Status {start.value} -> {new_status.value} by bob."] if won else []
    assert [c.body for c in await _history(engine)] == expected


def _reopenable(status: ApprovalStatus) -> MagicMock:
    row = MagicMock(spec=Approval)
    row.status, row.source, row.payload_hash = status.value, "agent_tool", None
    row.description, row.context = "d", {"a": 1}
    row.decided_by_user, row.decided_at = "bob", now_utc()
    return row


async def test_reopen_clears_the_decision_and_rehashes_a_sourced_context() -> None:
    row = _reopenable(ApprovalStatus.REVISION_REQUESTED)

    reopen_approval_for_review(MagicMock(), row, None, {"a": 2}, actor="alice")

    assert (row.status, row.decided_by_user, row.decided_at) == (ApprovalStatus.PENDING.value, None, None)
    assert (row.description, row.context, row.payload_hash) == ("d", {"a": 2}, payload_hash_of({"a": 2}))


async def test_reopen_refuses_any_other_status_and_writes_nothing() -> None:
    row, session = _reopenable(ApprovalStatus.APPROVED), MagicMock()

    with pytest.raises(ApprovalTransitionRefused):
        reopen_approval_for_review(session, row, "x", actor="alice")

    assert (row.status, row.description) == (ApprovalStatus.APPROVED.value, "d")
    session.add.assert_not_called()


@pytest.mark.parametrize("company", [None, uuid.uuid4()])
async def test_a_scoped_approval_is_announced_to_its_scope_only(company) -> None:
    row = MagicMock(spec=Approval)
    row.id, row.company_id, row.title, row.workflow_id, row.expires_at = uuid.uuid4(), company, "t", None, None
    publish = AsyncMock()

    with patch("events.bus.publish_event", publish):
        await ApprovalGateService(AsyncMock())._notify("approval_pending", row)

    assert [call.args[0] for call in publish.await_args_list] == ["global" if company is None else f"company:{company}"]


async def test_a_scoped_approval_cannot_be_given_an_expiry() -> None:
    session = FakeAsyncSession()

    with pytest.raises(ValueError, match="cannot carry expires_at"):
        await ApprovalGateService(session).create_approval(
            "t", "workflow_gate", company_id=uuid.uuid4(), expires_at=now_utc() + timedelta(days=1)
        )

    assert session.added == []


async def test_the_backfill_refresh_locks_the_pending_row_it_rewrites() -> None:
    from services import project_backfill_proposal as proposal

    existing = MagicMock(spec=Approval)
    existing.context = {"action": proposal.ACTION}
    session = FakeAsyncSession(results=[FakeResult([existing])])

    with patch.object(proposal, "get_async_session_factory", lambda: lambda: session):
        await proposal.propose_project_backfill(company_id=uuid.uuid4(), requested_by="u", preview={})

    sql = str(session.statements[0].compile(dialect=postgresql.dialect()))
    assert "approvals.status = " in sql and sql.rstrip().endswith("FOR UPDATE")
