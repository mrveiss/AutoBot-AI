# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The facts table and the registry name the same actions, and an unknown fact is never a no (#24661, #24664)."""

import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from services import approval_action_facts as facts
from services.approval_execution import ActionBlocked, review_decision
from services.approval_execution_proposer_test import registered  # noqa: F401 -- loads every registering module


def test_every_registered_action_has_facts_and_no_row_is_left_over(registered):  # noqa: F811
    production = {action for action in registered if not action.startswith("test.")}
    assert production - set(facts.ACTION_FACTS) == set(), "a registered action needs a row in ACTION_FACTS"
    assert set(facts.ACTION_FACTS) - production == set(), "a row names an action nothing registers"


def test_every_row_has_a_check_or_a_reason_why_none_is_needed():
    for action, row in facts.ACTION_FACTS.items():
        assert (row.check is None) != (row.no_check is None), action


@pytest.mark.parametrize(
    "context, expected",
    [
        ({"action": "kb_wipe"}, True),
        ({"action": "transcriber_store_relocate"}, False),
        ({"action": "secret_duplicate_cleanup", "survivor_id": "s"}, True),
        ({"action": "secret_duplicate_cleanup", "survivor_id": None}, False),
        ({"kind": "workspace_disposal"}, True),
        ({"kind": "attachment_orphan_files"}, False),
        ({"action": "nobody_registered_this"}, None),
        ({"kind": "nobody_listed_this"}, None),
        ({}, None),
        (None, None),
    ],
)
def test_removes_data_says_yes_no_or_unknown(context, expected):
    assert facts.removes_data(context) is expected


def _approval(**context):
    return SimpleNamespace(id=uuid.uuid4(), context=context)


def _with_check(monkeypatch, check):
    monkeypatch.setitem(facts.ACTION_FACTS, "probe", facts.ActionFacts(False, check=check))


@pytest.mark.asyncio
async def test_a_request_that_can_no_longer_run_is_refused_with_its_code_and_audited(monkeypatch):
    from services import approval_execution as execution

    audit = AsyncMock()
    monkeypatch.setattr(execution, "audit_log", audit)
    monkeypatch.setitem(execution._REGISTRY, "probe", AsyncMock())
    _with_check(monkeypatch, AsyncMock(return_value="chat_gone"))
    request, session = _approval(action="probe"), AsyncMock()
    with pytest.raises(ActionBlocked) as refusal:
        await review_decision(request, session, None)
    assert refusal.value.status_code == 409 and refusal.value.detail == {"blocked_reason": "chat_gone"}
    written = audit.await_args.kwargs
    assert written["result"] == "denied" and written["durable"] is True
    assert written["details"] == {"approval_id": str(request.id), "reason": "chat_gone"}
    session.add.assert_not_called()  # nothing of the entry rides on the session that is rolled back


@pytest.mark.asyncio
async def test_a_check_that_cannot_read_claims_nothing(monkeypatch):
    _with_check(monkeypatch, AsyncMock(side_effect=OSError("store down")))
    assert await facts.blocked_reason(_approval(action="probe"), None) is None


@pytest.mark.asyncio
async def test_the_transcriber_store_names_the_one_reason_that_applies(monkeypatch, tmp_path):
    from services import transcriber_store_relocation_action as action

    new = tmp_path / "new"
    monkeypatch.setattr(action, "store_location_overridden", lambda: False)
    monkeypatch.setattr(action, "transcriber_data_dir", lambda: new)
    config = SimpleNamespace(path=SimpleNamespace(resolve=lambda _sub: tmp_path / "old"))
    monkeypatch.setattr(action, "config", config)  # the settings model takes no attribute
    request = _approval(action=action.ACTION)
    assert await facts.blocked_reason(request, None) == "no_old_store"
    (tmp_path / "old").mkdir()
    (tmp_path / "old" / action.TRANSCRIBER_DB_NAME).touch()
    monkeypatch.setattr(action, "is_staged", lambda _new: True)
    assert await facts.blocked_reason(request, None) == "copy_already_staged"
    monkeypatch.setattr(action, "is_staged", lambda _new: False)
    monkeypatch.setattr(action, "destination_is_unused", lambda _new: False)
    assert await facts.blocked_reason(request, None) == "new_store_used"


@pytest.mark.asyncio
async def test_a_handler_that_returns_without_completing_is_recorded_as_such(monkeypatch):
    from services import approval_execution as execution

    async def _handler(approval, _session):
        execution.note_not_done(approval)

    recorded = AsyncMock()
    monkeypatch.setitem(execution._REGISTRY, "test.not_done", _handler)
    monkeypatch.setattr(execution, "_record_dispatch_failure", recorded)
    outcome = await execution._dispatch_action(_approval(), None, "test.not_done", None)
    assert outcome == (execution.OUTCOME_REFUSED, execution.REASON_REFUSED)
    recorded.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_check_that_takes_too_long_claims_nothing(monkeypatch):
    async def _slow(_approval, _session):
        await asyncio.sleep(1)
        return "chat_gone"

    monkeypatch.setattr(facts, "CHECK_TIMEOUT_S", 0.01)
    _with_check(monkeypatch, _slow)
    assert await facts.blocked_reason(_approval(action="probe"), None) is None


@pytest.mark.asyncio
async def test_a_failing_statement_in_a_check_ends_only_its_savepoint(monkeypatch):
    async def _failing(_approval, session):
        await session.execute(text("SELECT * FROM no_such_table"))

    monkeypatch.setitem(facts.ACTION_FACTS, "probe", facts.ActionFacts(False, check=_failing, needs_session=True))
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")  # canonical: ignore py-adhoc-db-engine
    async with AsyncSession(engine) as session:
        await session.execute(text("CREATE TABLE kept (n INTEGER)"))
        await session.execute(text("INSERT INTO kept VALUES (1)"))
        assert await facts.blocked_reason(_approval(action="probe"), session) is None
        assert session.in_transaction()
        assert (await session.execute(text("SELECT count(*) FROM kept"))).scalar() == 1
    await engine.dispose()


@pytest.mark.asyncio
async def test_a_run_that_did_not_finish_is_recorded_through_the_dispatcher_with_a_snapshot(monkeypatch):
    """The field re-key records its outcome from a frozen snapshot; the real approval is the one marked."""
    from services import approval_execution as execution
    from services import field_reseal_action, kb_cleanup_proposals

    monkeypatch.setattr(field_reseal_action, "load_previous_root_key", MagicMock(side_effect=RuntimeError))
    monkeypatch.setattr(kb_cleanup_proposals, "audit_log", AsyncMock(return_value=True))
    monkeypatch.setattr(execution, "audit_log", AsyncMock())
    session = AsyncMock()
    session.add = MagicMock()
    approval = _approval(action="probe.reseal")
    approval.decided_by_user = "alice"
    monkeypatch.setitem(execution._REGISTRY, "probe.reseal", field_reseal_action.execute_field_reseal)
    outcome = await execution._dispatch_action(approval, session, "probe.reseal", None)
    assert outcome == (execution.OUTCOME_REFUSED, execution.REASON_REFUSED)
    bodies = [call.args[0].body for call in session.add.call_args_list]
    assert "did NOT run" in bodies[0] and bodies[1].endswith(execution.NOT_DONE_REASON)
