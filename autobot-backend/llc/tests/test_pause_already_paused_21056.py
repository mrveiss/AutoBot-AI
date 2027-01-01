# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A repeated pause keeps the first pause (#21056); sprint pause counts and the resume race (#21238).

The fake session applies the UPDATEs ``ControlsService`` issues to one in-memory agent row, so
the sequence operator pause -> system pause -> resume is observable end to end.
"""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from llc.exceptions import AdapterAuthFailed, SubscriptionQuotaExhausted
from llc.models import ActivityEventType
from llc.scheduler.auth_failure import pause_after_auth_failure
from llc.scheduler.heartbeat_scheduler import LLCHeartbeatScheduler
from llc.services.controls_service import AgentNotPausableError, AgentNotResumableError, ControlsService
from testkit.fake_async_session import FakeAsyncSession, FakeResult

_CS = "llc.services.controls_service"
_HBS = "llc.scheduler.heartbeat_scheduler"


class _AgentSession(FakeAsyncSession):
    """Answers the agent row SELECT and applies the pause/resume UPDATEs to it.

    The pause UPDATE is conditional (``status NOT IN (:paused, :terminated)``) and returns the row's
    previous status through ``RETURNING``, as Postgres does; no row matches -> ``fetchone()`` is None.
    """

    def __init__(self, status="available", resume_after_first_pause=False):
        super().__init__()
        self.resume_after_first_pause = resume_after_first_pause
        self.agent = {"status": status, "pre_pause_status": None, "pause_reason": None, "id": uuid.uuid4()}
        self.updates = []
        self.selects = 0

    async def execute(self, statement, params=None, **kw):
        await super().execute(statement, params)
        sql = str(statement)
        if sql.startswith("SELECT status, pre_pause_status, pause_reason"):
            self.selects += 1
            a = self.agent
            row = None if a["status"] is None else (a["status"], a["pre_pause_status"], a["pause_reason"], a["id"])
            return SimpleNamespace(fetchone=lambda: row)
        if sql.startswith("UPDATE agent_org_nodes"):
            self.updates.append(params)
            row = self._apply(sql, params)
            if self.resume_after_first_pause and len(self.updates) == 1:
                # #21238: a resume commits between the failed conditional UPDATE and the re-read
                self.agent.update(status="available", pause_reason=None, pre_pause_status=None)
            return SimpleNamespace(fetchone=lambda: row)
        return FakeResult([])

    def _apply(self, sql, p):
        if "pause_reason = :reason" not in sql:
            assert "status <> :terminated" in sql, "the resume must be conditional in the statement"
            if self.agent["status"] in (None, p["terminated"]):
                return None
            self.agent.update(status=p["status"], pause_reason=None, pre_pause_status=None)
            return (self.agent["id"],)
        assert "pre_pause_status = status" in sql, "the previous status must come from the row, not a prior read"
        assert "status NOT IN (:paused, :terminated)" in sql, "the pause must be conditional in the statement"
        if self.agent["status"] in (None, p["paused"], p["terminated"]):
            return None
        before = self.agent["status"]
        self.agent.update(status=p["paused"], pause_reason=p["reason"], pre_pause_status=before)
        return (before, self.agent["id"])


def _log():
    log = AsyncMock()
    log.record = AsyncMock()
    return log


@pytest.fixture
def redis():
    client = AsyncMock()
    with patch(f"{_CS}.get_async_redis_client", AsyncMock(return_value=client)):
        yield client


async def _operator_pause(session, log):
    svc = ControlsService(activity_log=log)
    await svc.pause_agent(session, "co", "ag", "user-1", reason="operator hold")
    return svc


async def test_second_pause_keeps_first_reason_and_pre_pause_status(redis):
    session, log = _AgentSession("available"), _log()
    svc = await _operator_pause(session, log)
    assert session.agent["status"] == "paused"

    result = await svc.pause_agent(session, "co", "ag", None, reason="quota", actor_type="system")

    assert session.agent["status"] == "paused"
    assert session.agent["pause_reason"] == "operator hold"
    assert session.agent["pre_pause_status"] == "available"
    assert result["already_paused"] is True and result["pause_reason"] == "operator hold"
    assert redis.set.await_count == 2, "the Redis flag is still (re)set"


async def test_repeat_is_logged_as_a_noop(redis):
    session, log = _AgentSession("available"), _log()
    svc = await _operator_pause(session, log)

    await svc.pause_agent(session, "co", "ag", None, reason="quota", actor_type="system")

    assert log.record.await_count == 2
    kw = log.record.await_args.kwargs
    paused = {"status": "paused", "pause_reason": "operator hold"}
    assert kw["event_type"] == ActivityEventType.CONTROL_AGENT_PAUSE_REPEATED
    assert log.record.await_args_list[0].kwargs["event_type"] == ActivityEventType.CONTROL_AGENT_PAUSED
    assert kw["before"] == paused and kw["after"] == paused
    assert kw["actor_type"] == "system"
    assert kw["metadata"] == {
        "repeated_pause": "noop",
        "requested_reason": "quota",
        "requested_actor_type": "system",
    }


async def _resume_status(session, svc):
    return (await svc.resume_agent(session, "co", "ag", "user-1"))["status"]


async def test_quota_pause_during_operator_pause_resumes_to_original_status(redis):
    session, log = _AgentSession("available"), _log()
    svc = await _operator_pause(session, log)
    agent = {"agent_id": "ag", "company_id": "co"}
    exc = SubscriptionQuotaExhausted("ag", "quota gone")

    with (
        patch(f"{_HBS}.get_async_session_factory", return_value=lambda: session),
        patch(f"{_HBS}.ControlsService", return_value=svc),
    ):
        await LLCHeartbeatScheduler()._handle_quota_exhausted(agent, uuid.uuid4(), exc)

    assert session.agent["pause_reason"] == "operator hold"
    assert await _resume_status(session, svc) == "available"


async def test_auth_failure_pause_during_operator_pause_resumes_to_original_status(redis):
    session, log = _AgentSession("available"), _log()
    svc = await _operator_pause(session, log)
    failure = AdapterAuthFailed("claude_code", "ext-1", "failed", "auth")

    with (
        patch("llc.scheduler.auth_failure.get_async_session_factory", return_value=lambda: session),
        patch("llc.scheduler.auth_failure.ControlsService", return_value=svc),
    ):
        await pause_after_auth_failure(failure, {"agent_id": "ag", "company_id": "co"}, uuid.uuid4())

    assert session.agent["pause_reason"] == "operator hold"
    assert await _resume_status(session, svc) == "available"


async def test_pause_sprint_keeps_an_operator_pause(redis):
    """pause_sprint pauses through pause_agent, so the same guard covers it."""
    session, log = _AgentSession("available"), _log()
    svc = await _operator_pause(session, log)

    with (
        patch.object(svc, "_get_sprint", AsyncMock(return_value={"id": "sp"})),
        patch.object(svc, "_agents_in_sprint", AsyncMock(return_value=["ag"])),
    ):
        await svc.pause_sprint(session, "co", "sp", "user-2")

    assert session.agent["pause_reason"] == "operator hold"
    assert session.agent["pre_pause_status"] == "available"
    assert session.agent["status"] == "paused"


async def test_terminated_agent_is_refused_and_nothing_is_written(redis):
    session, log = _AgentSession("terminated"), _log()
    session.agent.update(pause_reason="fired for cause", pre_pause_status=None)
    before = dict(session.agent)
    svc = ControlsService(activity_log=log)

    with pytest.raises(AgentNotPausableError) as refused:
        await svc.pause_agent(session, "co", "ag", "user-1", reason="hold")

    assert refused.value.status == "terminated"
    assert session.agent == before
    log.record.assert_not_awaited()
    redis.set.assert_not_awaited()


async def test_terminated_agent_is_not_resumed_and_nothing_is_written(redis):
    """A termination has no way back: the agent stays terminated, stays paused in Redis, and no resume is logged."""
    session, log = _AgentSession("terminated"), _log()
    before = dict(session.agent)

    with pytest.raises(AgentNotResumableError) as refused:
        await ControlsService(activity_log=log).resume_agent(session, "co", "ag", "user-1")

    assert refused.value.status == "terminated"
    assert session.agent == before
    log.record.assert_not_awaited()
    redis.delete.assert_not_awaited()


async def test_sprint_resume_passes_over_an_agent_terminated_meanwhile(redis):
    """One agent terminated after the list was read does not stop the others, and is not counted."""
    log = _log()
    svc = ControlsService(activity_log=log)
    svc._get_sprint = AsyncMock(return_value={"id": "s"})
    svc._paused_agents_in_sprint = AsyncMock(return_value=["gone", "works"])
    svc.resume_agent = AsyncMock(side_effect=[AgentNotResumableError("gone", "terminated"), {}])

    assert await svc.resume_sprint(AsyncMock(), "co", "s", "user-1") == {"sprint_id": "s", "agents_resumed": 1}
    assert log.record.await_args.kwargs["after"] == {"agents_resumed": 1}


async def test_missing_agent_is_not_found_and_sets_no_flag(redis):
    from llc.services.controls_service import AgentNotFoundError

    session = _AgentSession(None)

    log = _log()
    with pytest.raises(AgentNotFoundError):
        await ControlsService(activity_log=log).pause_agent(session, "co", "ag", "user-1")
    log.record.assert_not_awaited()
    redis.set.assert_not_awaited()


async def test_first_pause_is_one_conditional_update_with_no_prior_read(redis):
    session = _AgentSession("in_sprint")

    await ControlsService(activity_log=_log()).pause_agent(session, "co", "ag", "user-1", reason="hold")

    assert len(session.updates) == 1 and session.selects == 0
    assert session.agent["pre_pause_status"] == "in_sprint"


async def test_pause_sprint_skips_a_terminated_agent(redis):
    session = _AgentSession("terminated")
    svc = ControlsService(activity_log=_log())

    with (
        patch.object(svc, "_get_sprint", AsyncMock(return_value={"id": "sp"})),
        patch.object(svc, "_agents_in_sprint", AsyncMock(return_value=["ag"])),
    ):
        await svc.pause_sprint(session, "co", "sp", "user-2")

    assert session.agent["status"] == "terminated"
    redis.set.assert_not_awaited()


async def test_auto_pause_of_a_terminated_agent_returns_false_and_writes_nothing(redis):
    session, log = _AgentSession("terminated"), _log()
    svc = ControlsService(activity_log=log)

    assert await svc.auto_pause_agent(session, "co", "ag", "subscription quota exhausted") is False
    assert session.agent["status"] == "terminated"
    log.record.assert_not_awaited()
    redis.set.assert_not_awaited()
    assert await svc.auto_pause_agent(_AgentSession("available"), "co", "ag", "quota") is True


async def test_pause_sprint_counts_only_the_agents_it_paused(redis):
    """#21238: one terminated agent in a sprint of three -> agents_paused == 2, in the result and the activity row."""
    log = _log()
    svc = ControlsService(activity_log=log)

    async def pause(session, company_id, agent_id, *args, **kwargs):
        if agent_id == "ag-2":
            raise AgentNotPausableError(agent_id, "terminated")
        return {"agent_id": agent_id}

    with (
        patch.object(svc, "_get_sprint", AsyncMock(return_value={"id": "sp"})),
        patch.object(svc, "_agents_in_sprint", AsyncMock(return_value=["ag-1", "ag-2", "ag-3"])),
        patch.object(svc, "pause_agent", AsyncMock(side_effect=pause)),
    ):
        result = await svc.pause_sprint(_AgentSession(), "co", "sp", "user-2")

    assert result["agents_paused"] == 2
    assert result["agents_skipped"] == ["ag-2"]
    sprint_rows = [c.kwargs for c in log.record.await_args_list if c.kwargs["entity_type"] == "sprint"]
    assert sprint_rows[0]["after"]["agents_paused"] == 2
    assert sprint_rows[0]["after"]["agents_skipped"] == ["ag-2"]


async def test_resume_racing_the_reread_retries_the_pause_instead_of_a_409(redis):
    """#21238: a pausable re-read retries the conditional UPDATE once; the agent ends paused."""
    session, log = _AgentSession("paused", resume_after_first_pause=True), _log()

    result = await ControlsService(activity_log=log).pause_agent(session, "co", "ag", "user-1", reason="hold")

    assert result["status"] == "paused" and "already_paused" not in result
    assert session.agent["status"] == "paused" and session.agent["pre_pause_status"] == "available"
    assert len(session.updates) == 2
    assert log.record.await_args.kwargs["event_type"] == ActivityEventType.CONTROL_AGENT_PAUSED
    redis.set.assert_awaited_once()
