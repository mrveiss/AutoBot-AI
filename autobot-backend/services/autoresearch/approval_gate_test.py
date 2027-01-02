# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The autoresearch approval is a row of the ``approvals`` table (#13421).

Decisions against a real schema are in ``tests/migrations/test_autoresearch_approval_rows_13421.py``.
"""

import uuid
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest

from autobot_shared.redis_mixin import AsyncRedisClientMixin
from autobot_shared.time_utils import now_utc
from services.approval_gate_service import ApprovalGateService
from services.approval_record_fields import stored_form
from testkit.fake_async_session import FakeAsyncSession

from . import approval_gate
from .approval_gate import ApprovalGate
from .auto_research_agent import AutoResearchAgent, ExperimentSession, ImprovementMetrics, ResearchHypothesis
from .config import AutoResearchConfig
from .meta_eval_harness import MetaEvalHarness, MetaEvalResult


@pytest.fixture
def filed(monkeypatch):
    """The session the gate writes to, and a recording Redis client that must stay unused."""
    session = FakeAsyncSession(assign_ids=uuid.uuid4)
    redis = AsyncMock()

    async def _quiet(self, event, approval):
        return None

    async def _redis(self):
        return redis

    monkeypatch.setattr(ApprovalGateService, "_notify", _quiet)
    monkeypatch.setattr(AsyncRedisClientMixin, "_get_redis", _redis)
    monkeypatch.setattr(approval_gate, "get_async_session_factory", lambda: lambda: session)
    return session, redis


@pytest.mark.asyncio
async def test_a_request_writes_one_pending_row_with_source_tier_owner_and_expiry(filed):
    session, _ = filed
    before = now_utc()

    await ApprovalGate().request_approval("s1", "e1", {"topic": "attention"}, owner_user="root")

    (row,) = session.added
    assert (row.status, row.source, row.risk_tier, row.owner_user) == ("pending", "autoresearch", "medium", "root")
    context = dict(row.context)
    assert before.timestamp() <= context.pop("requested_at") <= now_utc().timestamp()
    assert context == {"session_id": "s1", "experiment_id": "e1", "details": {"topic": "attention"}}
    wait = timedelta(seconds=approval_gate.APPROVAL_WAIT_SECONDS)
    assert before + wait <= row.expires_at <= now_utc() + wait


@pytest.mark.asyncio
async def test_a_request_writes_nothing_to_redis(filed):
    _, redis = filed

    await ApprovalGate().request_approval("s1", "e1", {})

    assert redis.mock_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,answer",
    [("approved", "approved"), ("rejected", "rejected"), ("expired", "timeout"), ("pending", "timeout")],
)
async def test_the_wait_answers_approved_only_for_an_approved_row(monkeypatch, status, answer):
    wait = AsyncMock(return_value=status)
    monkeypatch.setattr(approval_gate, "wait_for_decision", wait)
    row = MagicMock(id=uuid.uuid4(), expires_at=now_utc())

    assert await ApprovalGate().wait_for_approval(row, poll_interval=1.0) == answer
    wait.assert_awaited_once_with(row.id, row.expires_at, 1.0)


@pytest.mark.asyncio
async def test_a_request_that_cannot_be_written_is_not_waited_on_and_not_announced():
    gate = MagicMock(spec=ApprovalGate)
    gate.request_approval = AsyncMock(side_effect=OSError("database down"))
    gate.wait_for_approval = AsyncMock(return_value="approved")
    agent = AutoResearchAgent(config=AutoResearchConfig(), store=AsyncMock(), runner=AsyncMock(), approval_gate=gate)
    agent._notify_approval_needed = AsyncMock()
    metrics = ImprovementMetrics("e1", 5.0, 4.0, 1.0, 20.0, "kept")

    await agent._handle_approval_gate(ExperimentSession(topic="t"), MagicMock(id="e1"), metrics)

    gate.wait_for_approval.assert_not_awaited()
    agent._notify_approval_needed.assert_not_awaited()


def _refusing_gate():
    gate = MagicMock(spec=ApprovalGate)
    gate.request_approval = AsyncMock(side_effect=OSError("not filed: only the details are looked at"))
    return gate


def _what_the_approver_reads(gate):
    details = gate.request_approval.await_args.kwargs["details"]
    assert stored_form("autoresearch", "", details)[1] == details
    return details


@pytest.mark.asyncio
async def test_no_detail_of_a_research_request_is_masked_away_by_its_name():
    gate = _refusing_gate()
    agent = AutoResearchAgent(config=AutoResearchConfig(), store=AsyncMock(), runner=AsyncMock(), approval_gate=gate)
    session = ExperimentSession(topic="attention")
    session.hypotheses.append(ResearchHypothesis(statement="wider is better", rationale="capacity"))
    metrics = ImprovementMetrics("e1", 5.0, 4.0, 1.0, 20.0, "kept")

    await agent._handle_approval_gate(session, MagicMock(id="e1"), metrics)

    assert _what_the_approver_reads(gate)["metrics"]["improvement_pct"] == 20.0


@pytest.mark.asyncio
async def test_no_detail_of_a_meta_patch_request_is_masked_away_by_its_name():
    gate = _refusing_gate()
    harness = MetaEvalHarness.__new__(MetaEvalHarness)
    harness._gate, harness.config = gate, AutoResearchConfig()
    patch = MagicMock(patch_id="p1", target_path="module.py", rationale="simpler")

    await harness._request_and_wait("s1", patch, MetaEvalResult(tests_passed=3, tests_total=4))

    assert _what_the_approver_reads(gate)["tests_succeeded"] == 3
