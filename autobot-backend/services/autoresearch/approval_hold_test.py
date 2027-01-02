# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A result that needs approval is kept, and becomes the baseline, only after a yes (#13421)."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from .approval_gate import ApprovalGate
from .auto_research_agent import AutoResearchAgent, ExperimentSession
from .config import AutoResearchConfig
from .models import Experiment, ExperimentResult, ExperimentState
from .runner import ExperimentRunner

_BASELINE = 5.0


async def _iterate(decision, *, baseline_after_wait=_BASELINE, filed=True):
    """One iteration with the real runner evaluation; returns the experiment, metrics and store."""
    config = AutoResearchConfig()
    config.checkpoints_enabled = False
    store = AsyncMock()
    store.get_baseline.return_value = _BASELINE
    runner = ExperimentRunner(config=config, store=store)
    runner._execute_training = AsyncMock(return_value=ExperimentResult(val_bpb=4.0))

    async def _decide(_approval):
        experiment = store.save_experiment.await_args.args[0]
        assert experiment.state == ExperimentState.COMPLETED
        store.set_baseline.assert_not_awaited()
        store.get_baseline.return_value = baseline_after_wait
        return decision

    gate = MagicMock(spec=ApprovalGate)
    gate.check_approval_needed.return_value = True
    gate.request_approval = AsyncMock(side_effect=None if filed else OSError("database down"))
    gate.wait_for_approval = AsyncMock(side_effect=_decide)
    agent = AutoResearchAgent(config=config, store=store, runner=runner, approval_gate=gate)
    agent._web_search = AsyncMock(return_value=[])
    agent._notify_approval_needed = AsyncMock()
    session = ExperimentSession(topic="t")

    await agent._run_single_iteration(session, MagicMock(), 1, 1, 5.0)

    assert gate.wait_for_approval.await_count == int(filed)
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
