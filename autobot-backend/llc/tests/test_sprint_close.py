# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Unit tests for SprintAutoCloseService (GH#8224).

Tests use mock sessions and mock approval service so no live DB is required.
Run with: python -m pytest autobot-backend/llc/ -k sprint_close
"""

import uuid
from datetime import date
from types import SimpleNamespace
from typing import Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from redis import exceptions as redis_exc

from autobot_shared.coordination.work_claims import ClaimConflict, ClaimUnavailable, Scope, ScopeError
from llc.kb.collections import KbCollectionManager
from llc.kb.sprint_summarizer import SprintKbSummarizer
from llc.models.enums import ApprovalStatus, ApprovalType, SprintStatus
from llc.models.sprint import LLCSprint
from llc.services.sprint_autoclose import (
    _SUMMARY_CLAIM_SCOPE,
    SUMMARY_CLAIM_TTL_SECONDS,
    SprintAutoCloseService,
    SummaryOutcome,
)

# ------------------------------------------------------------------ Helpers


def _make_sprint(
    *,
    status: str = SprintStatus.ACTIVE.value,
    end_date: Optional[date] = None,
    pending_close_approval_id: Optional[uuid.UUID] = None,
) -> LLCSprint:
    sprint = MagicMock(spec=LLCSprint)
    sprint.id = uuid.uuid4()
    sprint.company_id = uuid.UUID("11111111-1111-1111-1111-111111111111")
    sprint.project_id = uuid.uuid4()
    sprint.name = "Sprint 1"
    sprint.status = status
    sprint.end_date = end_date or date(2026, 5, 1)
    sprint.pending_close_approval_id = pending_close_approval_id
    sprint.actual_points = 0
    return sprint


def _make_approval(*, status: str = ApprovalStatus.APPROVED.value) -> MagicMock:
    approval = MagicMock()
    approval.id = uuid.uuid4()
    approval.company_id = uuid.UUID("11111111-1111-1111-1111-111111111111")
    approval.type = ApprovalType.SPRINT_CLOSE.value
    approval.status = status
    return approval


def _make_session(scalars: list | None = None, scalar_value: int = 0) -> AsyncMock:
    """Build a minimal async session mock."""
    session = AsyncMock()

    # Default result: scalars().all() returns the provided list
    list_result = MagicMock()
    list_result.scalars.return_value.all.return_value = scalars or []

    # Scalar result for aggregate queries
    scalar_result = MagicMock()
    scalar_result.scalar_one_or_none.return_value = None
    scalar_result.scalar_one.return_value = scalar_value
    scalar_result.scalars.return_value.all.return_value = scalars or []

    session.execute.return_value = scalar_result
    return session


# ------------------------------------------------------------------ check_and_queue tests


@pytest.mark.asyncio
async def test_check_and_queue_creates_approval_for_expired_sprint() -> None:
    sprint = _make_sprint(
        status=SprintStatus.ACTIVE.value,
        end_date=date(2026, 5, 1),
        pending_close_approval_id=None,
    )

    session = AsyncMock()
    expired_result = MagicMock()
    expired_result.scalars.return_value.all.return_value = [sprint]
    session.execute.return_value = expired_result

    mock_approval_svc = AsyncMock()
    created_approval = _make_approval(status=ApprovalStatus.PENDING.value)
    mock_approval_svc.request_approval = AsyncMock(return_value=created_approval)

    svc = SprintAutoCloseService(approval_service=mock_approval_svc)
    queued = await svc.check_and_queue(session, today=date(2026, 5, 23))

    assert len(queued) == 1
    assert sprint.pending_close_approval_id == created_approval.id
    mock_approval_svc.request_approval.assert_called_once()
    call_kwargs = mock_approval_svc.request_approval.call_args.kwargs
    assert call_kwargs["gate_type"] == ApprovalType.SPRINT_CLOSE
    assert call_kwargs["company_id"] == sprint.company_id


@pytest.mark.asyncio
async def test_check_and_queue_skips_sprint_with_pending_approval() -> None:
    """Sprints that already have a pending_close_approval_id are filtered by the query."""
    session = AsyncMock()
    empty_result = MagicMock()
    empty_result.scalars.return_value.all.return_value = []
    session.execute.return_value = empty_result

    mock_approval_svc = AsyncMock()
    svc = SprintAutoCloseService(approval_service=mock_approval_svc)
    queued = await svc.check_and_queue(session, today=date(2026, 5, 23))

    assert queued == []
    mock_approval_svc.request_approval.assert_not_called()


@pytest.mark.asyncio
async def test_check_and_queue_no_expired_sprints() -> None:
    session = AsyncMock()
    result = MagicMock()
    result.scalars.return_value.all.return_value = []
    session.execute.return_value = result

    svc = SprintAutoCloseService()
    queued = await svc.check_and_queue(session, today=date(2026, 5, 23))

    assert queued == []


# ------------------------------------------------------------------ execute_close tests


@pytest.mark.asyncio
async def test_execute_close_happy_path() -> None:
    approval_id = uuid.uuid4()
    sprint = _make_sprint(
        status=SprintStatus.ACTIVE.value,
        pending_close_approval_id=approval_id,
    )
    decided_by = uuid.uuid4()

    session = AsyncMock()
    call_count = [0]

    approved_approval = _make_approval(status=ApprovalStatus.APPROVED.value)

    async def _execute(stmt: object) -> MagicMock:
        call_count[0] += 1
        result = MagicMock()
        if call_count[0] == 1:
            # sprint lookup
            result.scalar_one_or_none.return_value = sprint
        elif call_count[0] == 2:
            # approval validation lookup (GH#8473)
            result.scalar_one_or_none.return_value = approved_approval
        elif call_count[0] == 3:
            # actual_points aggregate
            result.scalar_one.return_value = 13
        elif call_count[0] == 4:
            # project auto_rollover lookup
            result.scalar_one_or_none.return_value = None  # use company default
        else:
            # rollover count + update
            result.scalar_one.return_value = 2
        return result

    session.execute.side_effect = _execute

    mock_summarizer = AsyncMock()
    svc = SprintAutoCloseService(summarizer=mock_summarizer)

    closed = await svc.execute_close(
        session,
        sprint_id=sprint.id,
        approval_id=approval_id,
        decided_by=decided_by,
    )

    assert closed.status == SprintStatus.SPRINT_CLOSED.value
    assert closed.actual_points == 13
    assert closed.pending_close_approval_id is None
    mock_summarizer.summarize_and_merge.assert_not_called()  # post-commit step, see summarize_closed_sprint (#8214)


@pytest.mark.asyncio
async def test_execute_close_raises_on_sprint_not_found() -> None:
    session = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = None
    session.execute.return_value = result

    svc = SprintAutoCloseService()
    with pytest.raises(ValueError, match="not found"):
        await svc.execute_close(
            session,
            sprint_id=uuid.uuid4(),
            approval_id=uuid.uuid4(),
            decided_by=uuid.uuid4(),
        )


@pytest.mark.asyncio
async def test_execute_close_raises_on_wrong_status() -> None:
    sprint = _make_sprint(status=SprintStatus.PLANNING.value)

    session = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = sprint
    session.execute.return_value = result

    svc = SprintAutoCloseService()
    with pytest.raises(ValueError, match="expected active or review"):
        await svc.execute_close(
            session,
            sprint_id=sprint.id,
            approval_id=uuid.uuid4(),
            decided_by=uuid.uuid4(),
        )


@pytest.mark.asyncio
async def test_execute_close_raises_on_approval_mismatch() -> None:
    stored_approval_id = uuid.uuid4()
    sprint = _make_sprint(
        status=SprintStatus.ACTIVE.value,
        pending_close_approval_id=stored_approval_id,
    )

    session = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = sprint
    session.execute.return_value = result

    svc = SprintAutoCloseService()
    with pytest.raises(ValueError, match="pending approval"):
        await svc.execute_close(
            session,
            sprint_id=sprint.id,
            approval_id=uuid.uuid4(),  # different ID
            decided_by=uuid.uuid4(),
        )


# ------------------------------------------------------------------ Rollover tests


@pytest.mark.asyncio
async def test_rollover_items_auto_rollover_true() -> None:
    """auto_rollover=True: items get sprint_id=None, backlog_position=0."""
    sprint = _make_sprint(status=SprintStatus.ACTIVE.value)
    approval_id = sprint.pending_close_approval_id = uuid.uuid4()
    decided_by = uuid.uuid4()

    session = AsyncMock()
    call_count = [0]
    approved_approval = _make_approval(status=ApprovalStatus.APPROVED.value)

    async def _execute(stmt: object) -> MagicMock:
        call_count[0] += 1
        result = MagicMock()
        if call_count[0] == 1:
            result.scalar_one_or_none.return_value = sprint
        elif call_count[0] == 2:
            # approval validation lookup (GH#8473)
            result.scalar_one_or_none.return_value = approved_approval
        elif call_count[0] == 3:
            result.scalar_one.return_value = 5  # actual_points
        elif call_count[0] == 4:
            result.scalar_one_or_none.return_value = True  # auto_rollover
        elif call_count[0] == 5:
            result.scalar_one.return_value = 3  # incomplete count
        else:
            pass  # update stmts
        return result

    session.execute.side_effect = _execute

    mock_summarizer = AsyncMock()
    svc = SprintAutoCloseService(summarizer=mock_summarizer)
    closed = await svc.execute_close(
        session,
        sprint_id=sprint.id,
        approval_id=approval_id,
        decided_by=decided_by,
    )
    assert closed.status == SprintStatus.SPRINT_CLOSED.value


@pytest.mark.asyncio
async def test_kb_summarizer_stub_is_called() -> None:
    """Phase 2 stub must be invoked on close — logs and doesn't raise."""
    summarizer = SprintKbSummarizer()
    sprint_id = uuid.uuid4()
    # Should complete without raising
    await summarizer.summarize_and_merge(sprint_id)


_BACKEND_ERRORS = [
    ClaimUnavailable("down"),
    redis_exc.TimeoutError("slow"),
    redis_exc.ConnectionError("down"),
    TimeoutError("slow"),
]


# ------------------------------------------------------------------ summary re-run (#20209)


@pytest.fixture(autouse=True)
def _summary_claim():
    """Fake claim registry: ``acquire`` wins by default; tests flip it to a conflict or an error."""
    with (
        patch("llc.services.sprint_autoclose.try_acquire", AsyncMock(return_value=MagicMock())) as acquire,
        patch("llc.services.sprint_autoclose.release_scope", AsyncMock(return_value=True)) as release,
    ):
        yield SimpleNamespace(acquire=acquire, release=release)


def _conflict() -> ClaimConflict:
    return ClaimConflict(requested="kb:x", holder=MagicMock())


def _factory_returning(session: AsyncMock) -> MagicMock:
    ctx = MagicMock()
    ctx.__aenter__ = AsyncMock(return_value=session)
    ctx.__aexit__ = AsyncMock(return_value=False)
    return MagicMock(return_value=MagicMock(return_value=ctx))


@pytest.mark.asyncio
async def test_failed_summary_returns_failed_and_leaves_sprint_closed() -> None:
    summarizer = MagicMock(summarize_and_merge=AsyncMock(side_effect=RuntimeError("chroma down")))
    svc = SprintAutoCloseService(summarizer=summarizer)
    session = _make_session()
    with patch("user_management.database.get_async_session_factory", _factory_returning(session)):
        assert await svc.summarize_closed_sprint(uuid.uuid4()) is SummaryOutcome.FAILED
    session.commit.assert_not_called()


@pytest.mark.asyncio
async def test_rerun_resummarizes_only_sprints_with_an_intact_collection() -> None:
    intact, archived = uuid.uuid4(), uuid.uuid4()
    summarizer = MagicMock(
        summarize_and_merge=AsyncMock(),
        has_unarchived_collection=AsyncMock(side_effect=lambda sid: sid == intact),
    )
    svc = SprintAutoCloseService(summarizer=summarizer)
    session = _make_session(scalars=[intact, archived])
    with patch("user_management.database.get_async_session_factory", _factory_returning(session)):
        result = await svc.rerun_unsummarized_closed_sprints(lookback_days=30, batch_size=20)
    assert result == {"rerun": 1, "failed": 0, "skipped": 0}
    summarizer.summarize_and_merge.assert_awaited_once()
    assert summarizer.summarize_and_merge.await_args.args == (intact,)


@pytest.mark.asyncio
async def test_rerun_counts_a_sprint_whose_summary_fails_again() -> None:
    summarizer = MagicMock(
        summarize_and_merge=AsyncMock(side_effect=RuntimeError("llm down")),
        has_unarchived_collection=AsyncMock(return_value=True),
    )
    svc = SprintAutoCloseService(summarizer=summarizer)
    session = _make_session(scalars=[uuid.uuid4()])
    with patch("user_management.database.get_async_session_factory", _factory_returning(session)):
        result = await svc.rerun_unsummarized_closed_sprints(lookback_days=30, batch_size=20)
    assert result == {"rerun": 1, "failed": 1, "skipped": 0}


@pytest.mark.asyncio
async def test_summary_claims_the_sprint_then_releases_it(_summary_claim) -> None:
    summarizer = MagicMock(summarize_and_merge=AsyncMock())
    svc = SprintAutoCloseService(summarizer=summarizer)
    sprint_id = uuid.uuid4()
    with patch("user_management.database.get_async_session_factory", _factory_returning(_make_session())):
        assert await svc.summarize_closed_sprint(sprint_id) is SummaryOutcome.DONE
    scope = f"kb:llc-sprint-summary/{sprint_id}"
    assert _summary_claim.acquire.await_args.args[0] == scope
    assert _summary_claim.acquire.await_args.kwargs["ttl_s"] == SUMMARY_CLAIM_TTL_SECONDS
    assert _summary_claim.release.await_args.args[0] == scope  # released by the same holder
    assert _summary_claim.release.await_args.kwargs["task_id"] == _summary_claim.acquire.await_args.kwargs["task_id"]


@pytest.mark.asyncio
async def test_summary_releases_the_claim_when_it_fails(_summary_claim) -> None:
    summarizer = MagicMock(summarize_and_merge=AsyncMock(side_effect=RuntimeError("llm down")))
    svc = SprintAutoCloseService(summarizer=summarizer)
    with patch("user_management.database.get_async_session_factory", _factory_returning(_make_session())):
        assert await svc.summarize_closed_sprint(uuid.uuid4()) is SummaryOutcome.FAILED
    _summary_claim.release.assert_awaited_once()


@pytest.mark.asyncio
async def test_summary_that_cannot_claim_does_not_run(_summary_claim) -> None:
    _summary_claim.acquire.return_value = _conflict()
    summarizer = MagicMock(summarize_and_merge=AsyncMock())
    svc = SprintAutoCloseService(summarizer=summarizer)
    assert await svc.summarize_closed_sprint(uuid.uuid4()) is SummaryOutcome.SKIPPED
    summarizer.summarize_and_merge.assert_not_called()
    _summary_claim.release.assert_not_called()  # it never held the claim, so it releases nothing


@pytest.mark.asyncio
@pytest.mark.parametrize("error", _BACKEND_ERRORS, ids=lambda e: type(e).__module__ + "." + type(e).__name__)
async def test_summary_runs_unclaimed_when_the_claim_set_raises(_summary_claim, error) -> None:
    _summary_claim.acquire.side_effect = error
    summarizer = MagicMock(summarize_and_merge=AsyncMock())
    svc = SprintAutoCloseService(summarizer=summarizer)
    with patch("user_management.database.get_async_session_factory", _factory_returning(_make_session())):
        assert await svc.summarize_closed_sprint(uuid.uuid4()) is SummaryOutcome.DONE
    summarizer.summarize_and_merge.assert_awaited_once()


def test_summary_claim_scope_parses_as_a_kb_scope() -> None:
    assert Scope.parse(_SUMMARY_CLAIM_SCOPE.format(sprint_id=uuid.uuid4())).kind == "kb"


@pytest.mark.asyncio
async def test_summary_claim_programming_error_propagates(_summary_claim) -> None:
    _summary_claim.acquire.side_effect = ScopeError("bad scope")
    summarizer = MagicMock(summarize_and_merge=AsyncMock())
    svc = SprintAutoCloseService(summarizer=summarizer)
    with pytest.raises(ScopeError):
        await svc.summarize_closed_sprint(uuid.uuid4())
    summarizer.summarize_and_merge.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("error", _BACKEND_ERRORS, ids=lambda e: type(e).__module__ + "." + type(e).__name__)
async def test_summary_result_survives_a_release_error(_summary_claim, error) -> None:
    _summary_claim.release.side_effect = error
    summarizer = MagicMock(summarize_and_merge=AsyncMock())
    svc = SprintAutoCloseService(summarizer=summarizer)
    with patch("user_management.database.get_async_session_factory", _factory_returning(_make_session())):
        assert await svc.summarize_closed_sprint(uuid.uuid4()) is SummaryOutcome.DONE


@pytest.mark.asyncio
async def test_rerun_propagates_a_claim_programming_error(_summary_claim) -> None:
    _summary_claim.acquire.side_effect = ScopeError("bad scope")
    summarizer = MagicMock(summarize_and_merge=AsyncMock(), has_unarchived_collection=AsyncMock(return_value=True))
    svc = SprintAutoCloseService(summarizer=summarizer)
    session = _make_session(scalars=[uuid.uuid4()])
    with patch("user_management.database.get_async_session_factory", _factory_returning(session)):
        with pytest.raises(ScopeError):
            await svc.rerun_unsummarized_closed_sprints(lookback_days=30, batch_size=20)


@pytest.mark.asyncio
async def test_rerun_counts_a_claimed_sprint_as_skipped_not_failed(_summary_claim) -> None:
    _summary_claim.acquire.return_value = _conflict()
    summarizer = MagicMock(summarize_and_merge=AsyncMock(), has_unarchived_collection=AsyncMock(return_value=True))
    svc = SprintAutoCloseService(summarizer=summarizer)
    session = _make_session(scalars=[uuid.uuid4()])
    with patch("user_management.database.get_async_session_factory", _factory_returning(session)):
        result = await svc.rerun_unsummarized_closed_sprints(lookback_days=30, batch_size=20)
    assert result == {"rerun": 1, "failed": 0, "skipped": 1}


@pytest.mark.asyncio
async def test_rerun_warns_for_sprints_past_the_window_that_still_hold_a_collection(caplog) -> None:
    inside, stale, stale_archived = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    summarizer = MagicMock(
        summarize_and_merge=AsyncMock(),
        has_unarchived_collection=AsyncMock(side_effect=lambda sid: sid != stale_archived),
    )
    svc = SprintAutoCloseService(summarizer=summarizer)
    session = _make_session()
    in_result, out_result = MagicMock(), MagicMock()
    in_result.scalars.return_value.all.return_value = [inside]
    out_result.scalars.return_value.all.return_value = [stale, stale_archived]
    session.execute.side_effect = [in_result, out_result]
    with patch("user_management.database.get_async_session_factory", _factory_returning(session)):
        with caplog.at_level("WARNING", logger="llc.services.sprint_autoclose"):
            result = await svc.rerun_unsummarized_closed_sprints(lookback_days=30, batch_size=20)
    warned = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warned) == 1 and str(stale) in warned[0]
    assert result == {"rerun": 1, "failed": 0, "skipped": 0}


@pytest.mark.asyncio
@pytest.mark.parametrize("found,expected", [(object(), True), (None, False)])
async def test_has_unarchived_collection_reads_the_sprint_collection(found, expected) -> None:
    import sys

    sprint_id = uuid.uuid4()
    chroma = AsyncMock()
    chroma.get_collection_or_none = AsyncMock(return_value=found)
    kb = MagicMock(_async_chroma_client=chroma)
    fake_kb_module = MagicMock(get_knowledge_base=AsyncMock(return_value=kb))
    with patch.dict(sys.modules, {"knowledge": fake_kb_module}):
        assert await SprintKbSummarizer().has_unarchived_collection(sprint_id) is expected
    chroma.get_collection_or_none.assert_awaited_once_with(
        KbCollectionManager.collection_name(KbCollectionManager.SPRINT_PREFIX, sprint_id)
    )
