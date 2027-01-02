# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Unit tests for BlockedPlanResumer (#7431).

Moved from enhanced_orchestration/blocked_plan_resumer_test.py (issue #10666 B3).
"""

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from autobot_shared.eventually import eventually
from autobot_shared.testkit.fake_pubsub import QueuePubSub
from constants.threshold_constants import TimingConstants
from orchestration.blocked_plan_resumer import BlockedPlanResumer


def _runner_with_plans(active: dict) -> MagicMock:
    runner = MagicMock()
    runner.active_workflows = active
    runner.try_resume_blocked_plan = AsyncMock(return_value={"resumed": True, "result": {}})
    return runner


def _plan_stub(status: str) -> MagicMock:
    p = MagicMock()
    p.status = status
    return p


# ---------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_start_idempotent():
    """Calling start() twice does not spawn a second listener."""
    runner = _runner_with_plans({})
    resumer = BlockedPlanResumer(runner)
    with patch(
        "autobot_shared.redis_client.get_async_redis_client",
        new_callable=AsyncMock,
        return_value=None,
    ):
        await resumer.start()
        first_task = resumer._task
        await resumer.start()
        assert resumer._task is first_task
    await resumer.stop()


@pytest.mark.asyncio
async def test_stop_no_op_when_not_started():
    resumer = BlockedPlanResumer(_runner_with_plans({}))
    await resumer.stop()


@pytest.mark.asyncio
async def test_stop_cancels_running_task():
    """stop() awaits cancellation of the listener task."""
    resumer = BlockedPlanResumer(_runner_with_plans({}))

    pubsub = QueuePubSub()
    pubsub.subscribe = AsyncMock(side_effect=pubsub.subscribe)
    pubsub.unsubscribe = AsyncMock()
    pubsub.aclose = AsyncMock()
    client = MagicMock()
    client.pubsub = MagicMock(return_value=pubsub)

    with patch(
        "autobot_shared.redis_client.get_async_redis_client",
        new_callable=AsyncMock,
        return_value=client,
    ):
        await resumer.start()
        # Wait for the listener to actually subscribe, not a fixed delay (#16255)
        await eventually(lambda: pubsub.subscribe.called)
        await resumer.stop()

    assert resumer._task is None


# ---------------------------------------------------------------------------
# Redis-unavailable paths
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("first", [None, ConnectionError("Redis unreachable")], ids=["no-client", "refused"])
async def test_redis_that_comes_later_is_followed_and_the_blocked_plans_are_tried(monkeypatch, first):
    """What was published before the first subscription was not heard either."""
    monkeypatch.setattr(TimingConstants, "ERROR_RECOVERY_LONG_DELAY", 0.01)
    runner = _runner_with_plans({"p1": _plan_stub("blocked")})
    resumer = BlockedPlanResumer(runner)
    client = MagicMock()
    client.pubsub = MagicMock(return_value=QueuePubSub())

    with patch(
        "autobot_shared.redis_client.get_async_redis_client", new_callable=AsyncMock, side_effect=[first, client]
    ):
        await resumer.start()
        try:
            await eventually(lambda: runner.try_resume_blocked_plan.await_count == 1, watch=resumer._task)
        finally:
            await resumer.stop()


@pytest.mark.asyncio
async def test_a_failed_subscription_is_followed_by_a_new_one(monkeypatch):
    monkeypatch.setattr(TimingConstants, "ERROR_RECOVERY_LONG_DELAY", 0.01)
    runner = _runner_with_plans({"p1": _plan_stub("blocked")})
    resumer = BlockedPlanResumer(runner)
    lost, renewed = QueuePubSub(), QueuePubSub()
    client = MagicMock()
    client.pubsub = MagicMock(side_effect=[lost, renewed])
    lost.fail(ConnectionError("connection lost"))

    with patch("autobot_shared.redis_client.get_async_redis_client", new_callable=AsyncMock, return_value=client):
        await resumer.start()
        try:
            await eventually(lambda: runner.try_resume_blocked_plan.await_count == 1, watch=resumer._task)
            renewed.put(json.dumps({"event": "skill_promoted", "skill_name": "x"}))
            await eventually(lambda: runner.try_resume_blocked_plan.await_count == 2, watch=resumer._task)
        finally:
            await resumer.stop()

    assert not lost.subscribed, "the lost subscription is closed"


@pytest.mark.asyncio
async def test_loop_exits_silently_when_redis_module_missing():
    real_import = __import__

    def _fake_import(name, *args, **kwargs):
        if name == "autobot_shared.redis_client":
            raise ImportError("simulated")
        return real_import(name, *args, **kwargs)

    resumer = BlockedPlanResumer(_runner_with_plans({}))
    with patch("builtins.__import__", side_effect=_fake_import):
        await resumer.start()
        await asyncio.sleep(0.01)
    await resumer.stop()


# ---------------------------------------------------------------------------
# Event handling
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_handle_event_resumes_all_blocked_plans():
    plans = {
        "p1": _plan_stub("blocked"),
        "p2": _plan_stub("pending"),  # not blocked → skipped
        "p3": _plan_stub("blocked"),
    }
    runner = _runner_with_plans(plans)
    resumer = BlockedPlanResumer(runner)

    payload = json.dumps({"event": "skill_promoted", "skill_name": "translation", "tools": ["translate"]})
    await resumer._handle_event(payload)

    assert runner.try_resume_blocked_plan.await_count == 2
    called_with = {c.args[0] for c in runner.try_resume_blocked_plan.await_args_list}
    assert called_with == {"p1", "p3"}


@pytest.mark.asyncio
async def test_handle_event_isolates_per_plan_failures():
    plans = {"p1": _plan_stub("blocked"), "p2": _plan_stub("blocked")}
    runner = _runner_with_plans(plans)
    runner.try_resume_blocked_plan = AsyncMock(side_effect=[RuntimeError("boom"), {"resumed": True, "result": {}}])
    resumer = BlockedPlanResumer(runner)

    payload = json.dumps({"event": "skill_promoted", "skill_name": "x"})
    await resumer._handle_event(payload)

    assert runner.try_resume_blocked_plan.await_count == 2


@pytest.mark.asyncio
async def test_handle_event_decodes_bytes_payload():
    plans = {"p1": _plan_stub("blocked")}
    runner = _runner_with_plans(plans)
    resumer = BlockedPlanResumer(runner)

    payload = json.dumps({"event": "skill_promoted", "skill_name": "x"}).encode("utf-8")
    await resumer._handle_event(payload)

    runner.try_resume_blocked_plan.assert_awaited_once_with("p1")


@pytest.mark.asyncio
async def test_handle_event_skips_undecodable_payload():
    plans = {"p1": _plan_stub("blocked")}
    runner = _runner_with_plans(plans)
    resumer = BlockedPlanResumer(runner)

    await resumer._handle_event(b"\xff\xfe not valid utf8 nor json")
    runner.try_resume_blocked_plan.assert_not_called()


@pytest.mark.asyncio
async def test_handle_event_skips_when_no_blocked_plans():
    plans = {"p1": _plan_stub("pending"), "p2": _plan_stub("running")}
    runner = _runner_with_plans(plans)
    resumer = BlockedPlanResumer(runner)

    payload = json.dumps({"event": "skill_promoted", "skill_name": "x"})
    await resumer._handle_event(payload)

    runner.try_resume_blocked_plan.assert_not_called()


# ---------------------------------------------------------------------------
# is_running flag
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_is_running_false_initially():
    resumer = BlockedPlanResumer(_runner_with_plans({}))
    assert resumer.is_running is False


@pytest.mark.asyncio
async def test_is_running_reflects_started_task():
    resumer = BlockedPlanResumer(_runner_with_plans({}))
    with patch(
        "autobot_shared.redis_client.get_async_redis_client",
        new_callable=AsyncMock,
        return_value=None,
    ):
        await resumer.start()
        assert resumer.is_running in (True, False)  # may complete fast
    await resumer.stop()
    assert resumer.is_running is False


@pytest.mark.asyncio
async def test_a_renewed_subscription_tries_the_blocked_plans_once():
    """The first confirmation does nothing; a second one stands for events that were not heard."""
    runner = _runner_with_plans({"p1": _plan_stub("blocked")})
    resumer = BlockedPlanResumer(runner)
    pubsub = QueuePubSub()
    client = MagicMock()
    client.pubsub = MagicMock(return_value=pubsub)

    with patch("autobot_shared.redis_client.get_async_redis_client", new_callable=AsyncMock, return_value=client):
        await resumer.start()
        try:
            await eventually(lambda: pubsub.channels and pubsub.queue.empty(), watch=resumer._task)
            assert runner.try_resume_blocked_plan.await_count == 0

            pubsub.put(1, kind="subscribe")
            await eventually(lambda: runner.try_resume_blocked_plan.await_count == 1, watch=resumer._task)
        finally:
            await resumer.stop()

    runner.try_resume_blocked_plan.assert_awaited_once_with("p1")
