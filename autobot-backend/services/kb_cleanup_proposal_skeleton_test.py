# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The proposal skeleton the per-action ``*_proposals`` modules share: lookup, title bound, create-or-none (#23552)."""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.ext.compiler import compiles

from models.approval import Approval, ApprovalStatus, ApprovalType
from services.kb_cleanup_proposals import (
    bounded_title,
    create_proposal_or_none,
    propose_logged,
    proposed_values,
    refuse_duplicate_pending,
    standing_contexts,
)

AGENT = "some-cleanup"
ACTION = "some_cleanup"


@compiles(JSONB, "sqlite")
def _jsonb_as_json(element, compiler, **kw):
    return "JSON"


@pytest.fixture
async def db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")  # canonical: ignore py-adhoc-db-engine
    async with engine.begin() as conn:
        await conn.run_sync(Approval.__table__.create)
    async with AsyncSession(engine, expire_on_commit=False) as session:
        yield session
    await engine.dispose()


async def _add(db, status: str, target: str, agent: str = AGENT, action: str = ACTION) -> None:
    db.add(
        Approval(
            title="t",
            approval_type=ApprovalType.DESTRUCTIVE_ACTION.value,
            status=status,
            requested_by_agent=agent,
            context={"action": action, "target": target},
        )
    )
    await db.commit()


@pytest.mark.parametrize(
    "status",
    [ApprovalStatus.PENDING.value, ApprovalStatus.REJECTED.value, ApprovalStatus.REVISION_REQUESTED.value],
)
async def test_a_pending_rejected_or_revision_requested_proposal_blocks_the_target(db, status) -> None:
    await _add(db, status, "x")
    assert await proposed_values(db, AGENT, ACTION, "target") == {"x"}


async def test_an_approved_proposal_and_another_agents_or_actions_do_not_block(db) -> None:
    await _add(db, ApprovalStatus.APPROVED.value, "approved")
    await _add(db, ApprovalStatus.PENDING.value, "other-agent", agent="someone-else")
    await _add(db, ApprovalStatus.PENDING.value, "other-action", action="another_cleanup")
    assert await proposed_values(db, AGENT, ACTION, "target") == set()


async def test_a_prefix_lookup_matches_every_requester_suffix(db) -> None:
    await _add(db, ApprovalStatus.PENDING.value, "a", agent=f"{AGENT}:alice")
    contexts = await standing_contexts(db, AGENT, ACTION, prefix=True)
    assert [c["target"] for c in contexts] == ["a"]
    assert await standing_contexts(db, AGENT, ACTION) == []


async def test_the_status_set_can_be_narrowed(db) -> None:
    await _add(db, ApprovalStatus.REJECTED.value, "denied")
    assert await standing_contexts(db, AGENT, ACTION, statuses=(ApprovalStatus.PENDING.value,)) == []


def test_a_title_is_bounded_to_the_column_with_an_ellipsis() -> None:
    limit = Approval.title.type.length
    long = bounded_title("x" * 1000)
    assert len(long) == limit and long.endswith("\u2026")
    assert bounded_title("short") == "short"


async def test_a_proposal_is_created_with_the_agent_context_and_a_bounded_title() -> None:
    service = SimpleNamespace(create_approval=AsyncMock(return_value="approval"))
    context = {"action": ACTION, "target": "x"}

    created = await create_proposal_or_none(
        MagicMock(), service, requested_by=AGENT, title="y" * 1000, description="why", context=context
    )

    assert created == "approval"
    kwargs = service.create_approval.await_args.kwargs
    assert kwargs["requested_by_agent"] == AGENT and kwargs["context"] == context
    assert kwargs["approval_type"] == ApprovalType.DESTRUCTIVE_ACTION.value
    assert kwargs["description"] == "why" and len(kwargs["title"]) == Approval.title.type.length
    assert "approval_id" not in kwargs


async def test_a_proposal_takes_the_id_its_audit_row_names() -> None:
    service = SimpleNamespace(create_approval=AsyncMock(return_value="approval"))
    named = uuid.uuid4()

    await create_proposal_or_none(
        MagicMock(), service, requested_by=AGENT, title="t", description="d", context={}, approval_id=named
    )

    assert service.create_approval.await_args.kwargs["approval_id"] == named


async def test_a_lost_unique_index_race_rolls_back_and_returns_none() -> None:
    db = MagicMock(rollback=AsyncMock())
    service = SimpleNamespace(
        create_approval=AsyncMock(
            side_effect=IntegrityError("insert", {}, Exception("UNIQUE constraint failed: approvals"))
        )
    )

    created = await create_proposal_or_none(
        db, service, requested_by=AGENT, title="t", description="d", context={"action": ACTION}
    )

    assert created is None
    db.rollback.assert_awaited_once()


async def test_propose_logged_returns_the_result_and_logs_a_failure_at_error(caplog) -> None:
    async def ok():
        return ["id"]

    async def broken():
        raise RuntimeError("db down")

    assert await propose_logged(ok(), "things", "items") == ["id"]
    with caplog.at_level("ERROR"):
        assert await propose_logged(broken(), "things", "items") is None
    assert "things" in caplog.text and "items kept" in caplog.text and "db down" in caplog.text


async def test_an_integrity_error_that_is_not_a_unique_violation_propagates() -> None:
    db = MagicMock(rollback=AsyncMock())
    failure = IntegrityError("insert", {}, Exception("FOREIGN KEY constraint failed"))
    service = SimpleNamespace(create_approval=AsyncMock(side_effect=failure))

    with pytest.raises(IntegrityError):
        await create_proposal_or_none(
            db, service, requested_by=AGENT, title="t", description="d", context={"action": ACTION}
        )

    db.rollback.assert_awaited_once()


async def test_a_write_back_to_pending_that_is_not_a_unique_violation_is_not_answered_409() -> None:
    db = MagicMock(rollback=AsyncMock())
    failure = IntegrityError("update", {}, Exception("FOREIGN KEY constraint failed"))

    with pytest.raises(IntegrityError) as raised:
        await refuse_duplicate_pending(db, failure)

    assert raised.value is failure
    db.rollback.assert_awaited_once()
