# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A result that needs approval is kept, and becomes the baseline, only after a yes (#13421)."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from autobot_shared.eventually import eventually

from .approval_gate import ApprovalGate
from .auto_research_agent import AutoResearchAgent, ExperimentSession
from .config import AutoResearchConfig
from .models import Experiment, ExperimentResult, ExperimentState
from .runner import ExperimentRunner
from .store import ExperimentStore

_BASELINE = 5.0


def _store():
    """A real store over a fake Redis; ``indexed`` is the state of each search-index write."""
    store = ExperimentStore(AutoResearchConfig())
    redis = AsyncMock()
    redis.get.return_value = None
    store._get_redis = AsyncMock(return_value=redis)
    store.get_baseline = AsyncMock(return_value=_BASELINE)
    store.set_baseline = AsyncMock()
    store.save_experiment = AsyncMock(wraps=store.save_experiment)
    store.indexed = []
    store._index_in_chromadb = AsyncMock(side_effect=lambda experiment: store.indexed.append(experiment.state))
    return store


def _agent(store, answer, filed=True):
    """An agent with the real runner evaluation; *answer* is what waiting for the approval does."""
    config = AutoResearchConfig()
    config.checkpoints_enabled = False
    runner = ExperimentRunner(config=config, store=store)
    runner._execute_training = AsyncMock(return_value=ExperimentResult(val_bpb=4.0))
    gate = MagicMock(spec=ApprovalGate)
    gate.check_approval_needed.return_value = True
    gate.request_approval = AsyncMock(side_effect=None if filed else OSError("database down"))
    gate.wait_for_approval = AsyncMock(side_effect=answer)
    agent = AutoResearchAgent(config=config, store=store, runner=runner, approval_gate=gate)
    agent._web_search = AsyncMock(return_value=[])
    agent._notify_approval_needed = AsyncMock()
    return agent


async def _iterate(decision, *, baseline_after_wait=_BASELINE, filed=True):
    """One iteration; returns the experiment, metrics and store."""
    store = _store()

    async def _decide(_approval):
        experiment = store.save_experiment.await_args.args[0]
        assert experiment.state == ExperimentState.COMPLETED
        store.set_baseline.assert_not_awaited()
        store.get_baseline.return_value = baseline_after_wait
        return decision

    agent = _agent(store, _decide, filed)
    session = ExperimentSession(topic="t")

    await agent._run_single_iteration(session, MagicMock(), 1, 1, 5.0)

    assert agent.approval_gate.wait_for_approval.await_count == int(filed)
    return store.save_experiment.await_args.args[0], session.results[0], store


@pytest.mark.asyncio
async def test_a_yes_keeps_the_experiment_and_moves_the_baseline():
    experiment, metrics, store = await _iterate("approved")

    assert (experiment.state, metrics.state) == (ExperimentState.KEPT, "kept")
    store.set_baseline.assert_awaited_once_with(4.0)


@pytest.mark.asyncio
@pytest.mark.parametrize("decision,filed", [("rejected", True), ("timeout", True), ("approved", False)])
async def test_without_a_yes_the_former_baseline_stays(decision, filed):
    experiment, metrics, store = await _iterate(decision, filed=filed)

    assert (experiment.state, metrics.state) == (ExperimentState.DISCARDED, "discarded")
    assert store.indexed == [ExperimentState.COMPLETED, ExperimentState.DISCARDED]
    store.set_baseline.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_run_cancelled_during_the_wait_discards_its_experiment():
    store = _store()

    async def _never(_approval):
        await asyncio.Event().wait()

    agent = _agent(store, _never)
    session = ExperimentSession(topic="t")
    run = asyncio.create_task(agent._run_single_iteration(session, MagicMock(), 1, 1, 5.0))
    await eventually(lambda: agent.approval_gate.wait_for_approval.await_count, watch=run)

    run.cancel()

    with pytest.raises(asyncio.CancelledError):
        await run
    assert session.results[0].state == "discarded"
    assert store.indexed == [ExperimentState.COMPLETED, ExperimentState.DISCARDED]
    store.set_baseline.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_yes_does_not_replace_a_baseline_that_became_better():
    experiment, _, store = await _iterate("approved", baseline_after_wait=3.0)

    assert experiment.state == ExperimentState.KEPT
    store.set_baseline.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_run_that_asks_for_no_approval_is_kept_at_once():
    store = AsyncMock()
    store.get_baseline.return_value = _BASELINE
    experiment = Experiment(result=ExperimentResult(val_bpb=4.0))

    await ExperimentRunner(config=AutoResearchConfig(), store=store)._evaluate_result(experiment)

    assert experiment.state == ExperimentState.KEPT
    store.set_baseline.assert_awaited_once_with(4.0)
