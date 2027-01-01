# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Older agent-written files are charged to the owner of their conversation only after a person said yes (#21123).

Real SQLite with the real schema, the real proposer, gate and executor. The approval session is a fake that keeps
what was added, and the owners of the conversations are a dictionary.
"""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import conversation_file_quota as quota
import conversation_file_quota_owner_existing as existing
from chat_history.session_lease import SessionLeaseTimeout
from conversation_file_manager import ConversationFileManager
from models.approval import Approval, ApprovalComment
from security.session_owner_errors import SessionOwnerUnreadable
from services import conversation_file_cleanup_scheduler as scheduler
from services import conversation_file_quota_owner_action as action
from services.approval_execution import action_needs_elevated_approver, is_server_only_action
from services.approval_gate_service import ApprovalGateService
from services.kb_cleanup_proposals import BLOCKING_STATUSES
from testkit.approval_chain import approval_chain  # noqa: F401 -- fixture
from testkit.fake_approval_session import ApprovalClaimSession, apply_update_claim
from testkit.fake_result import FakeResult

pytestmark = pytest.mark.asyncio

_UNREADABLE = object()


def _session() -> ApprovalClaimSession:
    """Answers the approval gate, and the question which requests of one requester stand already."""

    def _answer(statement):
        columns = [c.key for c in statement.selected_columns] if getattr(statement, "is_select", False) else []
        if columns != ["context"]:
            return apply_update_claim(session, statement)
        asked_for = statement.compile().params["requested_by_agent_1"]
        standing = [
            a for a in _requests(session) if a.requested_by_agent == asked_for and a.status in BLOCKING_STATUSES
        ]
        return FakeResult([a.context for a in standing])

    session = ApprovalClaimSession(default_result=_answer)
    return session


def _requests(session) -> list[Approval]:
    return [o for o in session.added if isinstance(o, Approval)]


class _Chats:
    """The owners of the conversations, as the chat files record them."""

    def __init__(self, owners: dict) -> None:
        self.owners = owners

    async def get_session_owner(self, session_id: str):
        owner = self.owners.get(session_id)
        if owner is _UNREADABLE:
            raise SessionOwnerUnreadable(session_id)
        return owner


def _audit_fakes(seen):
    """Stand-ins for the two audit writes; they keep what was written."""

    async def attempt(operation, **fields):
        seen.audit.append((operation, "attempted", fields))
        return SimpleNamespace(operation=operation) if seen.audit_ok else None

    async def outcome(event, result, failure=None, details=None):
        seen.audit.append((event.operation, result, failure or details))
        return seen.outcome_ok

    return attempt, outcome


@pytest.fixture
async def world(tmp_path, monkeypatch, approval_chain):  # noqa: F811
    manager = ConversationFileManager(storage_dir=tmp_path / "storage", db_path=tmp_path / "files.db")
    manager._initialize_schema()
    manager._invalidate_session_cache = AsyncMock()
    session = _session()
    seen = SimpleNamespace(
        manager=manager, session=session, chain=approval_chain, audit=[], audit_ok=True, outcome_ok=True
    )
    seen.owners = {"s-a": "alice", "s-b": "bob", "s-c": None, "s-d": _UNREADABLE}

    @asynccontextmanager
    async def opened():
        yield session

    attempt, outcome = _audit_fakes(seen)

    approval_chain.capture_audit("services.kb_cleanup_proposals.audit_log")
    monkeypatch.setattr("services.approval_execution._DECLINED_HANDLERS", {})
    monkeypatch.setattr(action, "ChatHistoryManager", lambda: _Chats(seen.owners))
    monkeypatch.setattr(action, "record_control_attempt", attempt)
    monkeypatch.setattr(action, "record_control_outcome", outcome)
    monkeypatch.setattr("conversation_file_manager.get_conversation_file_manager", AsyncMock(return_value=manager))
    monkeypatch.setattr("user_management.database.get_async_session_factory", lambda: opened)
    action.register_quota_owner_assign()
    return seen


async def _sql(manager, sql, args=()):
    connection = await manager._get_async_db_connection()
    try:
        async with connection.execute(sql, args) as cursor:
            rows = await cursor.fetchall()
        await connection.commit()
        return [tuple(row) for row in rows]
    finally:
        await connection.close()


async def _older_files(world) -> None:
    """Files as they were stored before #20678: none of them names who is charged."""
    manager = world.manager
    await manager.create_file("s-a", "a1.txt", "x" * 10, created_by="scribe", metadata={"agent_name": "scribe"})
    await manager.create_file("s-a", "a2.txt", "y" * 5, created_by="agent")  # by the tool, which names no agent
    await manager.create_file("s-b", "b.txt", "z" * 20, created_by="scribe", metadata={"agent_name": "scribe"})
    await manager.create_file("s-c", "c.txt", "c" * 7, created_by="scribe", metadata={"agent_name": "scribe"})
    await manager.create_file("s-d", "d.txt", "d" * 7, created_by="scribe", metadata={"agent_name": "scribe"})
    await manager.create_file("s-a", "mine.txt", "m" * 3, created_by="alice", file_type="created")
    await manager.add_file("s-a", b"uploaded", "up.txt", uploaded_by="agent")  # a person of that name
    await _sql(manager, "UPDATE conversation_files SET quota_owner = NULL")


async def _charged(world) -> dict:
    rows = await _sql(world.manager, "SELECT original_filename, quota_owner FROM conversation_files")
    return {name: owner for name, owner in rows if owner is not None}


async def _decide(world, decision: str):
    service = ApprovalGateService(world.session)
    decide = getattr(service, decision)
    await decide(world.session.approval.id, decided_by="root", author_type="human", comment=None)


async def test_the_request_names_the_files_of_agents_with_their_owner_and_changes_nothing(world):
    await _older_files(world)

    assert await action.propose_quota_owners(world.manager)

    request = world.session.approval
    assert (request.status, request.approval_type) == ("pending", "destructive_action")
    assert request.context == {
        "action": action.ACTION,
        "files": {"s-a": 2, "s-b": 1},
        "owners": {"s-a": "alice", "s-b": "bob"},
        "sizes": {"s-a": 15, "s-b": 20},
    }
    assert "3 files in 2 conversations." in request.description
    assert "2 files in conversations without a known owner stay as they are." in request.description
    assert "- alice: 15 B more" in request.description and "- bob: 20 B more" in request.description
    assert "- s-b: 1 by scribe, 20 B, charged to bob" in request.description
    assert await _charged(world) == {}, "asking changes nothing"
    assert world.chain.operations == ["conversation_file.quota_owner_proposed"]


async def test_an_owner_who_would_be_over_the_limit_is_pointed_out(world, monkeypatch):
    await _older_files(world)
    monkeypatch.setattr(quota, "USER_QUOTA_BYTES", 18)
    await action.propose_quota_owners(world.manager)
    lines = world.session.approval.description.splitlines()
    assert [line for line in lines if "over the limit" in line] == [
        "- bob: 20 B more (over the limit then: nothing new can be stored until files are deleted)"
    ]


async def test_files_the_owner_pays_for_already_are_not_counted_twice(world, monkeypatch):
    """An agent with the name of the owner: its files count against that name before and after."""
    world.owners["s-a"] = "scribe"
    await world.manager.create_file("s-a", "f.txt", "x" * 20, created_by="scribe", metadata={"agent_name": "scribe"})
    await _sql(world.manager, "UPDATE conversation_files SET quota_owner = NULL")
    monkeypatch.setattr(quota, "USER_QUOTA_BYTES", 30)
    await action.propose_quota_owners(world.manager)
    assert "over the limit" not in world.session.approval.description
    assert "- scribe: 0 B more" in world.session.approval.description


async def test_every_owner_over_the_limit_is_listed_before_the_others(world, monkeypatch):
    for number in range(14):
        world.owners[f"s-{number}"] = f"user-{number}"
        await world.manager.create_file(
            f"s-{number}",
            "f.txt",
            "x" * (30 if number < 12 else 40),
            created_by="scribe",
            metadata={"agent_name": "scribe"},
        )
    await _sql(world.manager, "UPDATE conversation_files SET quota_owner = NULL")
    over = frozenset(f"user-{number}" for number in range(12))
    monkeypatch.setattr(existing, "_over_quota", AsyncMock(return_value=over))
    await action.propose_quota_owners(world.manager)
    per_owner = world.session.approval.description.split("Per owner:\n")[1].split("\n\n")[0].splitlines()
    assert {line.split(":")[0][2:] for line in per_owner[:-1]} == over
    assert per_owner[-1] == "- and 2 more"


async def test_an_owner_that_is_no_name_counts_as_unknown(world):
    await _older_files(world)
    world.owners.update({"s-a": {"username": "alice"}, "s-b": 7})
    assert await action.propose_quota_owners(world.manager) is None
    assert _requests(world.session) == []


async def test_nobody_is_asked_twice_and_a_refusal_stands(world):
    await _older_files(world)
    assert await action.propose_quota_owners(world.manager)
    assert await action.propose_quota_owners(world.manager) is None
    await _decide(world, "reject")
    assert await action.propose_quota_owners(world.manager) is None
    assert len(_requests(world.session)) == 1
    assert await _charged(world) == {}
    assert ("conversation_file.quota_owner_assign", "denied") in [(o, k["result"]) for o, k in world.chain.audited]


async def test_a_yes_charges_the_files_of_the_agents_and_no_others(world):
    await _older_files(world)
    await action.propose_quota_owners(world.manager)
    await _decide(world, "approve")

    assert await _charged(world) == {"a1.txt": "alice", "a2.txt": "alice", "b.txt": "bob"}
    writers = await _sql(world.manager, "SELECT DISTINCT uploaded_by FROM conversation_files ORDER BY uploaded_by")
    assert writers == [("agent",), ("alice",), ("scribe",)], "who wrote a file stays recorded"
    assert [(operation, result) for operation, result, _ in world.audit] == [
        ("conversation_file.quota_owner_assign", "attempted"),
        ("conversation_file.quota_owner_assign", "success"),
    ]
    assert world.audit[0][2]["user_id"] == "root"
    comments = [o.body for o in world.session.added if isinstance(o, ApprovalComment)]
    assert any("3 files in 2 conversations are charged" in body for body in comments)


async def test_a_conversation_with_another_owner_since_is_left_out(world):
    await _older_files(world)
    await action.propose_quota_owners(world.manager)
    world.owners["s-b"] = "carol"
    await _decide(world, "approve")
    assert await _charged(world) == {"a1.txt": "alice", "a2.txt": "alice"}


async def test_more_files_than_were_approved_change_nothing(world):
    await _older_files(world)
    await action.propose_quota_owners(world.manager)
    await world.manager.create_file("s-b", "new.txt", "n", created_by="scribe", metadata={"agent_name": "scribe"})
    await _sql(world.manager, "UPDATE conversation_files SET quota_owner = NULL")
    await _decide(world, "approve")
    assert await _charged(world) == {}
    assert world.audit[-1][:2] == ("conversation_file.quota_owner_assign", "failed")


async def test_fewer_files_in_one_conversation_do_not_make_room_for_more_in_another(world):
    await _older_files(world)
    await action.propose_quota_owners(world.manager)
    await _sql(world.manager, "DELETE FROM conversation_files WHERE original_filename = 'a1.txt'")
    await world.manager.create_file("s-b", "new.txt", "n", created_by="scribe", metadata={"agent_name": "scribe"})
    await _sql(world.manager, "UPDATE conversation_files SET quota_owner = NULL")
    await _decide(world, "approve")
    assert await _charged(world) == {}, "3 files were approved and 3 are in scope, but not the same per conversation"


async def test_what_leaves_a_name_counts_off_what_comes_to_it(world, monkeypatch):
    """An agent is called "alice": its 90 bytes go to bob while 20 bytes come to alice."""
    world.owners.update({"s-a": "bob", "s-b": "alice"})
    await world.manager.create_file("s-a", "f.txt", "x" * 90, created_by="alice", metadata={"agent_name": "alice"})
    await world.manager.create_file("s-b", "g.txt", "y" * 20, created_by="scribe", metadata={"agent_name": "scribe"})
    await _sql(world.manager, "UPDATE conversation_files SET quota_owner = NULL")
    monkeypatch.setattr(quota, "USER_QUOTA_BYTES", 100)
    await action.propose_quota_owners(world.manager)
    description = world.session.approval.description
    assert "- alice: 70 B less" in description and "- bob: 90 B more" in description
    assert "over the limit" not in description


async def test_files_that_grew_since_the_request_change_nothing(world):
    await _older_files(world)
    await action.propose_quota_owners(world.manager)
    await _sql(world.manager, "UPDATE conversation_files SET file_size = 999 WHERE original_filename = 'b.txt'")
    await _decide(world, "approve")
    assert await _charged(world) == {}
    assert world.audit[-1][:2] == ("conversation_file.quota_owner_assign", "failed")


async def test_an_owner_that_changes_while_the_run_is_on_is_not_charged(world, monkeypatch):
    await _older_files(world)
    await action.propose_quota_owners(world.manager)
    attempt = action.record_control_attempt

    async def change_then_record(operation, **fields):
        world.owners["s-b"] = "carol"
        return await attempt(operation, **fields)

    monkeypatch.setattr(action, "record_control_attempt", change_then_record)
    await _decide(world, "approve")
    assert await _charged(world) == {"a1.txt": "alice", "a2.txt": "alice"}


async def test_a_conversation_whose_lease_is_taken_stays_as_it_is(world, monkeypatch):
    await _older_files(world)
    await action.propose_quota_owners(world.manager)
    lease = existing.session_lease

    @asynccontextmanager
    async def busy(session_id, operation, wait_s=None):
        if session_id == "s-b":
            raise SessionLeaseTimeout(session_id, None, wait_s)
        async with lease(session_id, operation, wait_s) as held:
            yield held

    monkeypatch.setattr(existing, "session_lease", busy)
    await _decide(world, "approve")
    assert await _charged(world) == {"a1.txt": "alice", "a2.txt": "alice"}


async def test_no_request_is_raised_while_an_approved_one_runs(world, monkeypatch):
    """The run holds the lock that every proposer takes first."""
    await _older_files(world)
    await action.propose_quota_owners(world.manager)
    steps = []

    @asynccontextmanager
    async def locked(name):
        steps.append(f"lock {name}")
        yield
        steps.append("unlock")

    async def charge(*_args):
        steps.append("charge")
        return 0, 0

    monkeypatch.setattr(action, "no_proposal_while", locked)
    monkeypatch.setattr(action, "charge_to_owners", charge)
    await _decide(world, "approve")
    assert steps == [f"lock {action.ACTION}", "charge", "unlock"]


async def test_a_missing_outcome_entry_is_said_on_the_approval(world):
    await _older_files(world)
    await action.propose_quota_owners(world.manager)
    world.outcome_ok = False
    await _decide(world, "approve")
    comments = [o.body for o in world.session.added if isinstance(o, ApprovalComment)]
    assert any("audit entry for this outcome" in body for body in comments)


async def test_without_an_audit_entry_nothing_is_changed(world):
    await _older_files(world)
    await action.propose_quota_owners(world.manager)
    world.audit_ok = False
    await _decide(world, "approve")
    assert await _charged(world) == {}


async def test_files_that_already_name_an_owner_raise_no_request(world):
    await world.manager.create_file(
        "s-a", "a.txt", "x", created_by="scribe", metadata={"agent_name": "scribe"}, quota_owner="alice"
    )
    assert await action.propose_quota_owners(world.manager) is None
    assert _requests(world.session) == []


async def test_the_sweep_of_the_server_raises_the_request(world, monkeypatch):
    await _older_files(world)
    monkeypatch.setattr("services.scheduler_toggles.is_scheduler_enabled", AsyncMock(return_value=True))
    app = SimpleNamespace(state=SimpleNamespace(conversation_file_manager=world.manager))
    await scheduler.ConversationFileCleanupScheduler(app, poll_interval=60)._tick()
    assert world.session.approval.context["action"] == action.ACTION


async def test_only_an_admin_decides_and_no_route_can_create_it(world):
    assert is_server_only_action(action.ACTION) and action_needs_elevated_approver(action.ACTION)
