# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Older MCP client tokens are re-keyed only by an approved action, which can stop and run again (#22818, #17038)."""

import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import fakeredis
import fakeredis.aioredis
import pytest

from migrations.baseline import INDEX_MARKERS
from migrations.pending_unique import pending_where
from models import approval as model
from models.approval import Approval, ApprovalComment
from services import approval_execution
from services import mcp_client_tokens as tokens
from services import mcp_token_rekey_action as action
from services.audit.outcome import FAILED, SUCCESS
from testkit.fake_async_session import FakeAsyncSession

RAWS = {"tok-1": "raw-value-one", "tok-2": "raw-value-two"}
ATTEMPT = SimpleNamespace(id="attempt-1")


@pytest.fixture
def store(monkeypatch):
    """Two tokens of the older form, behind the client the action asks for."""
    server = fakeredis.FakeServer()
    planted = fakeredis.FakeRedis(server=server, decode_responses=True)
    for token_id, raw in RAWS.items():
        planted.set(f"mcp:token:by_secret:{raw}", json.dumps({"token_id": token_id, "scopes": ["kb"]}))
        planted.set(f"mcp:token:id:{token_id}", raw)
        planted.sadd("mcp:tokens:index", token_id)

    async def _client(database: str = "main"):
        return fakeredis.aioredis.FakeRedis(server=server, decode_responses=True)

    monkeypatch.setattr(action, "get_async_redis_client", _client)
    return planted


@pytest.fixture
def audit(monkeypatch):
    attempt, outcome = AsyncMock(return_value=ATTEMPT), AsyncMock(return_value=True)
    monkeypatch.setattr(action, "record_control_attempt", attempt)
    monkeypatch.setattr(action, "record_control_outcome", outcome)
    return SimpleNamespace(attempt=attempt, outcome=outcome)


def _approved() -> Approval:
    approval = Approval(id=uuid.uuid4(), status="approved", context={"action": action.ACTION, "scope": "all"})
    approval_execution.set_verified_decider(approval, uuid.uuid4())
    return approval


def _old_forms(store) -> set[str]:
    return {token_id for token_id, raw in RAWS.items() if store.get(f"mcp:token:id:{token_id}") == raw}


async def _working(raw: str) -> bool:
    return await tokens.use_token(await action.get_async_redis_client(), raw) is not None


def test_only_the_server_proposes_it_and_only_an_administrator_approves_it():
    action.register_mcp_token_rekey_action()
    assert approval_execution.is_server_only_action(action.ACTION)
    assert approval_execution.action_needs_elevated_approver(action.ACTION)


def test_the_database_admits_one_pending_proposal():
    assert model.PENDING_MCP_TOKENS_REKEY_WHERE == pending_where(action.ACTION)
    assert ("approvals", model.PENDING_MCP_TOKENS_REKEY_INDEX) in INDEX_MARKERS["20270101_144"]


@pytest.mark.asyncio
async def test_an_approved_run_moves_every_token_and_its_trail_names_no_secret(store, audit):
    approval, session = _approved(), FakeAsyncSession()

    await action.execute_mcp_token_rekey(approval, session)

    assert _old_forms(store) == set()
    assert all([await _working(raw) for raw in RAWS.values()])
    assert audit.attempt.await_args.kwargs["details"] == {"approval_id": str(approval.id)}
    assert audit.outcome.await_args.args[:2] == (ATTEMPT, SUCCESS)
    assert audit.outcome.await_args.args[3]["ids"]["rekeyed"] == ["tok-1", "tok-2"]
    comments = [c.body for c in session.added if isinstance(c, ApprovalComment)]
    assert comments == ["2 token(s) are now stored as a digest; 0 left as they were."]
    trail = repr(audit.attempt.await_args) + repr(audit.outcome.await_args) + "".join(comments)
    assert not [raw for raw in RAWS.values() if raw in trail]


@pytest.mark.asyncio
async def test_without_a_verified_decider_nothing_changes(store, audit):
    with pytest.raises(approval_execution.ActionRefused):
        await action.execute_mcp_token_rekey(Approval(id=uuid.uuid4(), status="approved"), FakeAsyncSession())
    assert _old_forms(store) == set(RAWS)
    audit.attempt.assert_not_awaited()


@pytest.mark.asyncio
async def test_without_an_audit_row_nothing_changes(store, audit):
    audit.attempt.return_value = None
    with pytest.raises(RuntimeError, match="audit row"):
        await action.execute_mcp_token_rekey(_approved(), FakeAsyncSession())
    assert _old_forms(store) == set(RAWS)


@pytest.mark.asyncio
async def test_a_run_that_stops_leaves_every_token_working_and_the_next_one_finishes(store, audit, monkeypatch):
    async def _stops_at_the_second(redis, token_id):
        if token_id == "tok-2":
            raise ConnectionError("down")
        return await tokens.rekey_token(redis, token_id)

    with monkeypatch.context() as stopping:
        stopping.setattr(action, "rekey_token", _stops_at_the_second)
        with pytest.raises(ConnectionError):
            await action.execute_mcp_token_rekey(_approved(), FakeAsyncSession())

    moved = {"ids": {"rekeyed": ["tok-1"], "unchanged": [], "busy": []}}
    assert audit.outcome.await_args.args == (ATTEMPT, FAILED, "ConnectionError", moved)
    assert _old_forms(store) == {"tok-2"}
    assert all([await _working(raw) for raw in RAWS.values()])

    await action.execute_mcp_token_rekey(_approved(), FakeAsyncSession())
    assert audit.outcome.await_args.args[3]["ids"]["rekeyed"] == ["tok-2"]
    assert _old_forms(store) == set()


@pytest.mark.asyncio
async def test_a_token_left_in_its_older_form_is_reported_as_not_done(store, audit, monkeypatch):
    monkeypatch.setattr(action, "rekey_token", AsyncMock(return_value="busy"))
    with pytest.raises(RuntimeError, match="propose again"):
        await action.execute_mcp_token_rekey(_approved(), FakeAsyncSession())
    assert audit.outcome.await_args.args[1:3] == (FAILED, "partial")
