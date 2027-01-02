# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#19582 review (PR #19598): a stale run never blocks, and a wake never fails the write.

* A QUEUED or RUNNING row older than the stalled-run sweep's deadline (left by a crash
  or restart) does not count as the agent being busy: a new run still claims RUNNING
  and an event still wakes the agent. A fresh one still blocks both.
* An agent ``trigger_manual`` refuses, and a ``dispatch_run`` that raises after
  commit, are logged; the user's comment or assignment write still succeeds.

The per-agent claim lock itself needs real row locks:
``tests/migrations/test_run_claim_lock_19582.py``.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from llc.models.enums import LLCRunStatus, WorkItemStatus
from llc.models.heartbeat_run import LLCHeartbeatRun
from llc.models.work_item import LLCWorkItem
from llc.scheduler import stalled_run_sweep
from llc.scheduler.heartbeat_scheduler import LLCHeartbeatScheduler
from llc.scheduler.run_status import NO_ORG_NODE_REASON, SUPERSEDED_REASON, RunSuperseded, mark_running
from llc.tests import test_event_wakes_19582 as base
from llc.tests.test_event_wakes_19582 import _COMPANY, _agent, _assign, _item, _runs, _update_assignee
from models.agent_org import AgentOrgNode

pytestmark = pytest.mark.asyncio

#: The sibling module's fixtures: the same in-memory schema and dispatch recorder.
factory, dispatched = base.factory, base.dispatched

#: Ages either side of the sweep's deadline: a minute past it, and a minute old.
_STALE = timedelta(seconds=stalled_run_sweep.stall_timeout_seconds() + 60)
_FRESH = timedelta(seconds=60)


async def _old_run(factory, node: AgentOrgNode, status: str, age: timedelta) -> uuid.UUID:  # noqa: ANN001
    """A tick's run of *node*, *age* old: started then for RUNNING, created and last changed then for QUEUED."""
    then = datetime.now(timezone.utc) - age
    started = then if status == LLCRunStatus.RUNNING.value else None
    async with factory() as session:
        run = LLCHeartbeatRun(
            id=uuid.uuid4(),
            company_id=_COMPANY,
            agent_id=node.agent_id,
            invocation_source="scheduler",
            status=status,
            started_at=started,
            created_at=then,
            updated_at=then,
        )
        session.add(run)
        await session.commit()
        return run.id


async def _queued_run(factory, node: AgentOrgNode) -> uuid.UUID:  # noqa: ANN001
    return await _old_run(factory, node, LLCRunStatus.QUEUED.value, timedelta(0))


# -- HIGH 2: staleness is bounded by the sweep's deadline ---------------------------------


@pytest.mark.parametrize("status", [LLCRunStatus.RUNNING.value, LLCRunStatus.QUEUED.value])
@pytest.mark.parametrize(("age", "blocks"), [(_STALE, False), (_FRESH, True)], ids=["stale", "fresh"])
async def test_only_a_live_run_blocks_a_wake(
    factory, dispatched, status: str, age: timedelta, blocks: bool  # noqa: ANN001
) -> None:
    node = await _agent(factory)
    leftover = await _old_run(factory, node, status, age)
    await _assign(factory, node)
    woken = [r.id for r in await _runs(factory, node.agent_id) if r.id != leftover]
    assert (woken == []) is blocks, f"a {status} run aged {age} must {'' if blocks else 'not '}block a wake"
    assert (dispatched == []) is blocks


@pytest.mark.parametrize(("age", "blocks"), [(_STALE, False), (_FRESH, True)], ids=["stale", "fresh"])
async def test_only_a_live_running_run_supersedes_a_new_run(
    factory, age: timedelta, blocks: bool  # noqa: ANN001
) -> None:
    node = await _agent(factory)
    await _old_run(factory, node, LLCRunStatus.RUNNING.value, age)
    new = await _queued_run(factory, node)
    if blocks:
        with pytest.raises(RunSuperseded):
            await mark_running(factory, new)
        expected = LLCRunStatus.SKIPPED.value
        async with factory() as session:
            assert (await session.get(LLCHeartbeatRun, new)).error == SUPERSEDED_REASON
    else:
        assert await mark_running(factory, new) == 0
        expected = LLCRunStatus.RUNNING.value
    async with factory() as session:
        assert (await session.get(LLCHeartbeatRun, new)).status == expected


async def test_an_agent_with_no_org_node_row_is_refused_the_claim(factory, caplog) -> None:  # noqa: ANN001
    """#19642: nothing to row-lock means the claim is refused, loudly, not taken unserialized."""
    ghost = AgentOrgNode(id=uuid.uuid4(), agent_id="ghost-agent", name="Ghost", company_id=_COMPANY)  # never added
    run_id = await _queued_run(factory, ghost)
    with caplog.at_level("WARNING"), pytest.raises(RunSuperseded):
        await mark_running(factory, run_id)
    assert "ghost-agent" in caplog.text and str(run_id) in caplog.text
    async with factory() as session:
        row = await session.get(LLCHeartbeatRun, run_id)
    assert row.status == LLCRunStatus.SKIPPED.value and row.error == NO_ORG_NODE_REASON


async def test_a_superseded_run_with_no_row_still_raises_run_superseded(factory, caplog) -> None:  # noqa: ANN001
    """#21476: a missing run row keeps the old behaviour -- RunSuperseded, not the failure path."""
    missing = uuid.uuid4()
    with (
        caplog.at_level("WARNING"),
        patch("llc.scheduler.run_status._mark_failed") as failed,
        pytest.raises(RunSuperseded),
    ):
        await mark_running(factory, missing)
    failed.assert_not_called()
    assert str(missing) in caplog.text and "superseded run row missing; nothing to release" in caplog.text


async def test_a_superseded_run_releases_the_checkouts_it_was_stamped_with(factory) -> None:  # noqa: ANN001
    """#21476: a SKIPPED run is never swept, so the item it holds must go back to the queue with it."""
    node = await _agent(factory)
    await _old_run(factory, node, LLCRunStatus.RUNNING.value, _FRESH)
    queued = await _queued_run(factory, node)
    item_id = await _item(factory, assignee=str(node.id))
    async with factory() as session:
        item = await session.get(LLCWorkItem, item_id)
        item.status, item.checkout_run_id = WorkItemStatus.IN_PROGRESS, str(queued)
        await session.commit()
    with pytest.raises(RunSuperseded):
        await mark_running(factory, queued)
    async with factory() as session:
        item = await session.get(LLCWorkItem, item_id)
    assert item.checkout_run_id is None and item.status == WorkItemStatus.READY


# -- MEDIUM 1 + 2: a wake that cannot start never fails the user's write ------------------


async def _assignee(factory, item_id: uuid.UUID) -> str:  # noqa: ANN001
    async with factory() as session:
        return (await session.get(LLCWorkItem, item_id)).assignee_agent_id


async def test_an_unconfigured_agent_does_not_fail_the_assignment(factory, dispatched, caplog) -> None:  # noqa: ANN001
    node = await _agent(factory)
    item_id = await _item(factory)
    refused = ValueError(f"Agent {node.agent_id!r} not found or not configured")
    with patch.object(LLCHeartbeatScheduler, "trigger_manual", side_effect=refused):
        async with factory() as session:
            await _update_assignee(session, item_id, node)
            await session.commit()
    assert str(await _assignee(factory, item_id)) == str(node.id)  # the write stands
    assert await _runs(factory, node.agent_id) == [] and dispatched == []
    assert "not found or not configured" in caplog.text


async def test_a_dispatch_that_raises_after_commit_does_not_fail_the_commit(
    factory, dispatched, caplog
) -> None:  # noqa: ANN001
    node = await _agent(factory)
    item_id = await _item(factory)
    with patch.object(LLCHeartbeatScheduler, "dispatch_run", side_effect=RuntimeError("no running event loop")):
        async with factory() as session:
            await _update_assignee(session, item_id, node)
            await session.commit()  # must return normally: the data is already durable
    assert str(await _assignee(factory, item_id)) == str(node.id)
    (run,) = await _runs(factory, node.agent_id)
    assert run.status == LLCRunStatus.QUEUED.value  # left for the stalled-run sweep (#16817)
    assert "dispatch of run" in caplog.text
