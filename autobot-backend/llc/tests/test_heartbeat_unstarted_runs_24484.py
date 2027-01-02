# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A wakeup whose run never starts: left by a stopped process, cancelled, or failing at the claim (#24484).

On the harness of ``test_heartbeat_controls_24484``: ``dispatch_run`` is a recorder, so a run stays QUEUED until the
test claims it, which is what a process that stops right after the commit leaves behind.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import update
from sqlalchemy.dialects import postgresql

from autobot_shared.time_utils import now_utc
from llc.api import runs as runs_api
from llc.models.enums import LLCRunStatus
from llc.models.heartbeat_run import LLCHeartbeatRun
from llc.scheduler import run_status, session_checkpointer
from llc.scheduler.run_status import RunSuperseded, mark_running, rate_limited_run_of
from llc.services.run_liveness import stall_timeout_seconds
from llc.tests import test_heartbeat_controls_24484 as _controls
from models.heartbeat import STOPPED_STATUSES
from services.delegated_heartbeat import BUSY, RATE_LIMITED, DelegatedHeartbeat
from testkit.fake_async_session import FakeAsyncSession

ACTIVE = _controls.ACTIVE
_agent, _requests, _runs = _controls._agent, _controls._requests, _controls._wakes._runs

#: The sibling modules' fixtures: the same schema, dispatch recorder and controls.
loop_factory, factory = _controls.loop_factory, _controls.factory
dispatched, controls = _controls.dispatched, _controls.controls

pytestmark = pytest.mark.asyncio

QUEUED = LLCRunStatus.QUEUED.value
_ORPHANED = timedelta(seconds=session_checkpointer.QUEUED_RUN_GRACE_SECONDS + 60)


async def _change(factory, run_id: uuid.UUID, **values: object) -> None:  # noqa: ANN001
    async with factory() as session:
        await session.execute(update(LLCHeartbeatRun).where(LLCHeartbeatRun.id == run_id).values(**values))
        await session.commit()


async def _status(factory, run_id: uuid.UUID) -> str:  # noqa: ANN001
    async with factory() as session:
        return (await session.get(LLCHeartbeatRun, run_id)).status


@pytest.fixture
def schedule():  # noqa: ANN201
    """The Redis client the recovery puts an agent on the schedule with."""
    return AsyncMock()


@pytest.fixture
def poll(factory, schedule, monkeypatch):  # noqa: ANN001, ANN201
    """One poll of the session checkpointer."""
    monkeypatch.setattr(session_checkpointer, "get_async_session_factory", lambda: factory)
    monkeypatch.setattr(session_checkpointer, "get_async_redis_client", AsyncMock(return_value=schedule))
    return session_checkpointer.SessionCheckpointer()._tick


# -- a run its process never started ------------------------------------------


async def test_a_run_left_queued_by_a_stopped_process_frees_its_agent(
    factory, dispatched, controls, poll  # noqa: ANN001
) -> None:
    node = await _agent(factory, ACTIVE)
    await controls.wakeup(node.agent_id)
    ((_, left, _),) = dispatched
    await _change(factory, left, updated_at=now_utc() - _ORPHANED)

    await poll()
    assert await _status(factory, left) == LLCRunStatus.INTERRUPTED.value

    await controls.start_pending()
    (request,) = await _requests(factory, node.agent_id)
    assert len(dispatched) == 2 and request.consumed_by_run_id == dispatched[1][1]


@pytest.mark.parametrize(("past_the_stall_limit", "woken"), [(-60, True), (60, False)], ids=["recent", "stale"])
async def test_a_stale_queued_run_is_kept_for_the_sweep_and_wakes_nobody(
    factory, dispatched, controls, poll, schedule, past_the_stall_limit, woken  # noqa: ANN001
) -> None:
    node = await _agent(factory, ACTIVE)
    await controls.wakeup(node.agent_id)
    ((_, left, _),) = dispatched
    unchanged = timedelta(seconds=stall_timeout_seconds() + past_the_stall_limit)
    await _change(factory, left, created_at=now_utc() - unchanged, updated_at=now_utc() - unchanged)

    await poll()

    assert await _status(factory, left) == (LLCRunStatus.INTERRUPTED.value if woken else QUEUED)
    assert [set(call.args[1]) for call in schedule.zadd.await_args_list] == ([{node.agent_id}] if woken else [])


@pytest.mark.parametrize("created", [timedelta(0), timedelta(days=1)], ids=["new", "resumed"])
async def test_a_run_that_is_about_to_start_is_left_alone(
    factory, dispatched, controls, poll, created  # noqa: ANN001
) -> None:
    node = await _agent(factory, ACTIVE)
    await controls.wakeup(node.agent_id)
    ((_, run_id, _),) = dispatched
    await _change(factory, run_id, created_at=now_utc() - created, updated_at=now_utc())

    await poll()

    assert await _status(factory, run_id) == QUEUED
    assert await mark_running(factory, run_id) == 0


async def test_a_recovered_run_cannot_be_started_by_a_late_task(
    factory, dispatched, controls, poll  # noqa: ANN001
) -> None:
    node = await _agent(factory, ACTIVE)
    await controls.wakeup(node.agent_id)
    ((_, late, _),) = dispatched
    await _change(factory, late, updated_at=now_utc() - _ORPHANED)
    await poll()

    with pytest.raises(RunSuperseded):
        await mark_running(factory, late)
    assert await _status(factory, late) == LLCRunStatus.INTERRUPTED.value


# -- a cancelled run -----------------------------------------------------------


async def test_a_run_cancelled_before_it_started_is_not_started_again(
    factory, dispatched, controls, monkeypatch  # noqa: ANN001
) -> None:
    monkeypatch.setattr(runs_api, "get_adapter_for_agent", AsyncMock(return_value=None))
    node = await _agent(factory, ACTIVE)
    await controls.wakeup(node.agent_id)
    ((_, run_id, _),) = dispatched

    async with factory() as session:
        tenant = SimpleNamespace(org_id=node.company_id)
        await runs_api.cancel_run(node.agent_id, str(run_id), session, {"id": str(uuid.uuid4())}, tenant)

    (request,) = await _requests(factory, node.agent_id)
    assert request.consumed_at is not None
    await controls.start_pending()
    assert len(dispatched) == 1
    with pytest.raises(RunSuperseded):  # its task had not reached the claim yet
        await mark_running(factory, run_id)
    assert await _status(factory, run_id) == LLCRunStatus.CANCELLED.value


# -- a claim that fails ----------------------------------------------------------


async def _fail_the_claim(factory, run_id: uuid.UUID) -> None:  # noqa: ANN001
    assert await mark_running(factory, run_id) is None
    assert await _status(factory, run_id) == LLCRunStatus.FAILED.value


async def _ended(factory, run_id: uuid.UUID, seconds_ago: int) -> None:  # noqa: ANN001
    await _change(factory, run_id, finished_at=now_utc() - timedelta(seconds=seconds_ago))


async def test_the_poll_waits_longer_after_each_failed_claim(
    factory, dispatched, controls, monkeypatch  # noqa: ANN001
) -> None:
    monkeypatch.setattr(run_status, "_refusal_reason", AsyncMock(side_effect=ConnectionError("db down")))
    node = await _agent(factory, ACTIVE)
    await controls.wakeup(node.agent_id)
    await _fail_the_claim(factory, dispatched[0][1])

    await controls.start_pending()
    assert len(dispatched) == 1
    await _ended(factory, dispatched[0][1], seconds_ago=3)
    await controls.start_pending()
    assert len(dispatched) == 2

    await _fail_the_claim(factory, dispatched[1][1])
    await _ended(factory, dispatched[1][1], seconds_ago=3)
    await controls.start_pending()
    assert len(dispatched) == 2
    await _ended(factory, dispatched[1][1], seconds_ago=5)
    await controls.start_pending()
    assert len(dispatched) == 3


@pytest.mark.parametrize(("retry_in", "runs"), [(60, 1), (-1, 2)], ids=["waiting", "over"])
async def test_the_poll_waits_as_long_as_the_provider_asked(
    factory, dispatched, controls, retry_in, runs  # noqa: ANN001
) -> None:
    node = await _agent(factory, ACTIVE)
    await controls.wakeup(node.agent_id)
    ((_, refused, _),) = dispatched
    assert await mark_running(factory, refused) == 0
    await _change(
        factory,
        refused,
        status=LLCRunStatus.RATE_LIMITED.value,
        retry_after=now_utc() + timedelta(seconds=retry_in),
    )

    await controls.wakeup(node.agent_id)

    assert len(dispatched) == runs


async def test_no_start_shortens_the_wait_the_provider_asked_for(factory, dispatched, controls) -> None:  # noqa: ANN001
    node = await _agent(factory, ACTIVE)
    await controls.wakeup(node.agent_id)
    ((_, refused, _),) = dispatched
    assert await mark_running(factory, refused) == 0
    assert await controls.trigger_now(node.agent_id) == BUSY
    await _change(
        factory, refused, status=LLCRunStatus.RATE_LIMITED.value, retry_after=now_utc() + timedelta(seconds=60)
    )

    assert await controls.trigger_now(node.agent_id) == RATE_LIMITED
    await controls.wakeup(node.agent_id)
    assert len(dispatched) == 1

    await _change(factory, refused, retry_after=now_utc() - timedelta(seconds=1))
    assert await controls.trigger_now(node.agent_id) is None


async def test_the_schedule_waits_for_an_older_run_whose_wait_is_not_over(
    factory, dispatched, controls  # noqa: ANN001
) -> None:
    """It asks what the trigger asks: a newer limited run whose wait is over does not hide the open one."""
    node = await _agent(factory, ACTIVE)
    limited, over = LLCRunStatus.RATE_LIMITED.value, now_utc() - timedelta(seconds=1)
    for index in range(2):
        assert await controls.trigger_now(node.agent_id) is None
        made = now_utc() + timedelta(seconds=index)  # the database's own clock may give both the same second
        await _change(factory, dispatched[index][1], status=limited, retry_after=over, created_at=made)
    older, newer = (run_id for _, run_id, _ in dispatched)
    async with factory() as session:
        assert (await rate_limited_run_of(session, node.agent_id)).id == newer

    await _change(factory, older, retry_after=now_utc() + timedelta(seconds=60))

    async with factory() as session:
        assert (await rate_limited_run_of(session, node.agent_id)).id == older


@pytest.mark.parametrize("ended", [LLCRunStatus.CANCELLED.value, LLCRunStatus.INTERRUPTED.value])
async def test_a_failed_claim_keeps_what_ended_the_run_in_the_meantime(
    factory, dispatched, controls, monkeypatch, ended  # noqa: ANN001
) -> None:
    node = await _agent(factory, ACTIVE)
    await controls.wakeup(node.agent_id)
    ((_, run_id, _),) = dispatched

    async def _ended_then_down(*_args) -> None:  # noqa: ANN002
        await _change(factory, run_id, status=ended)
        raise ConnectionError("db down")

    monkeypatch.setattr(run_status, "_claim_or_supersede", _ended_then_down)
    assert await mark_running(factory, run_id) is None
    assert await _status(factory, run_id) == ended


@pytest.mark.parametrize(("queued_for", "busy"), [(60, True), (stall_timeout_seconds() + 60, False)])
async def test_a_resumed_run_keeps_its_agent_busy_from_when_it_was_queued_again(
    factory, dispatched, controls, queued_for, busy  # noqa: ANN001
) -> None:
    node = await _agent(factory, ACTIVE)
    await controls.wakeup(node.agent_id)
    ((_, resumed, _),) = dispatched
    first_attempt = now_utc() - timedelta(seconds=stall_timeout_seconds() * 2)
    queued_again = now_utc() - timedelta(seconds=queued_for)
    await _change(factory, resumed, created_at=first_attempt, started_at=first_attempt, updated_at=queued_again)

    assert (await controls.trigger_now(node.agent_id) == BUSY) is busy


@pytest.mark.parametrize("stop", sorted(STOPPED_STATUSES))
async def test_a_stop_between_the_making_and_the_claim_of_a_run_counts(
    factory, dispatched, controls, stop  # noqa: ANN001
) -> None:
    node = await _agent(factory, ACTIVE)
    await controls.wakeup(node.agent_id)
    ((_, run_id, _),) = dispatched
    await _controls._set_heartbeat(factory, node.agent_id, stop)

    with pytest.raises(RunSuperseded):
        await mark_running(factory, run_id)

    (run,) = await _runs(factory, node.agent_id)
    (request,) = await _requests(factory, node.agent_id)
    assert (run.status, run.error) == (LLCRunStatus.SKIPPED.value, run_status.STOPPED_REASON)
    assert request.consumed_at is None


async def test_an_explicit_trigger_does_not_wait_after_a_failed_claim(
    factory, dispatched, controls, monkeypatch  # noqa: ANN001
) -> None:
    node = await _agent(factory, ACTIVE)
    await controls.wakeup(node.agent_id)
    with monkeypatch.context() as broken:
        broken.setattr(run_status, "_refusal_reason", AsyncMock(side_effect=ConnectionError("db down")))
        await _fail_the_claim(factory, dispatched[0][1])

    assert await controls.trigger_now(node.agent_id) is None
    assert await mark_running(factory, dispatched[1][1]) == 0
    assert len(await _runs(factory, node.agent_id)) == 2


# -- a locked state row ------------------------------------------------------------


@pytest.mark.parametrize(("start", "waits"), [("_start_next_pending", False), ("trigger_now", True)])
async def test_only_an_explicit_trigger_waits_for_a_locked_state(start: str, waits: bool) -> None:
    session = FakeAsyncSession()
    await getattr(DelegatedHeartbeat(lambda: session, runner=None), start)("a1")
    sql = str(session.statements[0].compile(dialect=postgresql.dialect()))
    assert "FOR UPDATE" in sql and ("SKIP LOCKED" not in sql) is waits
