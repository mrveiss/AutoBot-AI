# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Accepting known audit chain findings through an approval (#23983).

The chain is the seeded SQLite one of ``integrity_test``, the published state is fakeredis, and a proposal goes
through the real route and the real approval gate. The same path against PostgreSQL, with the database guard,
is in ``tests/migrations/test_audit_acceptance.py``.
"""

import uuid
from unittest.mock import AsyncMock, MagicMock

import fakeredis
import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import delete, insert, select, update
from sqlalchemy.exc import IntegrityError

import api.audit as route
import services.audit.integrity_test as base
from autobot_shared import audit_chain as chain
from autobot_shared.user_management.models.audit_chain_anchor import ACCEPTANCE_KIND
from models.approval import Approval, ApprovalComment
from services import approval_execution, approval_four_eyes, audit_acceptance_action
from services.approval_gate_service import ApprovalGateService
from services.audit import audit, chain_head, chain_watch, db_guard, integrity
from testkit.approval_chain import approval_chain  # noqa: F401 -- fixture
from testkit.fake_approval_session import ApprovalClaimSession

chained = base.chained

_PROPOSER, _APPROVER = uuid.UUID(int=1), uuid.UUID(int=2)
_AUDIT, _ANCHORS = base._AUDIT, base._ANCHORS
_REASON = "restored from our own backup"


def _admin(user_id: uuid.UUID = _PROPOSER) -> dict:
    return {"user_id": str(user_id), "username": "ada", "role": "admin", "auth_method": "jwt", "login_token": True}


async def _rows(sessions, table=_AUDIT) -> list[tuple]:
    async with sessions() as session:
        return [tuple(row) for row in await session.execute(select(table).order_by(*table.primary_key))]


async def _append(sessions, action: str, details: dict | None = None) -> None:
    async with sessions.begin() as session:
        stmt = select(_AUDIT.c.chain_seq, _AUDIT.c.row_hash).where(_AUDIT.c.chain_seq.is_not(None))
        seq, head = (await session.execute(stmt.order_by(_AUDIT.c.chain_seq.desc()).limit(1))).one()
        await session.execute(insert(_AUDIT).values(**base._values(seq + 1, head, action, details)))


@pytest_asyncio.fixture
async def world(chained, approval_chain, monkeypatch):  # noqa: F811
    """``(sessionmaker, approval chain)``: a published chain, two admins, and failure events written as rows."""
    sessions, _ = chained
    client = fakeredis.FakeAsyncRedis()
    monkeypatch.setattr(chain_head, "get_async_redis_client", AsyncMock(return_value=client))
    monkeypatch.setattr(chain_head, "chain_key", lambda: (base.KEY, "kid"))
    monkeypatch.setattr(chain_watch, "_last_report", None)
    monkeypatch.setattr(db_guard, "ensure_on", AsyncMock(return_value=False))
    monkeypatch.setattr(db_guard, "check", AsyncMock())
    monkeypatch.setattr(audit_acceptance_action, "db_session_context", sessions.begin)
    monkeypatch.setattr(audit_acceptance_action, "chain_key", lambda: (base.KEY, "kid"))
    monkeypatch.setattr(approval_four_eyes, "_platform_admin_ids", AsyncMock(return_value={_PROPOSER, _APPROVER}))

    async def _record(event) -> bool:
        await _append(sessions, event.action, event.metadata)
        return True

    monkeypatch.setattr(audit, "record", AsyncMock(side_effect=_record))
    monkeypatch.setattr(audit, "record_committed", AsyncMock(return_value=True))
    approval_chain.capture_audit("services.kb_cleanup_proposals.audit_log")
    audit_acceptance_action.register_audit_findings_accept()
    await chain_watch.verify_scheduled()  # publishes the head
    yield sessions, approval_chain
    await client.aclose()


async def _propose(session, reason: str = _REASON, user: dict | None = None):
    return await route.propose_audit_acceptance(
        request=MagicMock(),
        body=route.AuditAcceptanceRequest(reason=reason),
        current_user=user or _admin(),
        session=session,
        _human=None,
        admin_check=True,
    )


async def _approve(session, decider: uuid.UUID = _APPROVER) -> None:
    await ApprovalGateService(session).approve(
        session.approval.id, decided_by="bob", comment=None, author_type="human", decider_id=decider
    )


async def _accept() -> ApprovalClaimSession:
    session = ApprovalClaimSession()
    await _propose(session)
    await _approve(session)
    return session


async def _edit(sessions, seq: int, action: str = "auth.logout") -> None:
    await base._mutate(sessions, update(_AUDIT).where(_AUDIT.c.chain_seq == seq).values(action=action))


def _comments(session) -> str:
    return "\n".join(o.body for o in session.added if isinstance(o, ApprovalComment))


def _pair() -> list:
    """The audit rows of the acceptance itself: the attempt, then how it ended."""
    return [call.args[0] for call in audit.record_committed.await_args_list]


@pytest.mark.asyncio
async def test_accepted_findings_no_longer_fail_and_are_listed_with_who_and_why(world) -> None:
    sessions, _ = world
    await _edit(sessions, 3)
    await _accept()
    report = await chain_watch.verify_scheduled(full=True)
    assert report.ok and report.findings == [] and report.accepted_counts == {chain.MODIFIED: 1}
    (listed,) = integrity.report_summary(report)["accepted_findings"]
    assert (listed["kind"], listed["seq"], listed["reason"]) == (chain.MODIFIED, 3, _REASON)
    assert (listed["proposed_by"], listed["accepted_by"]) == (str(_PROPOSER), str(_APPROVER))
    assert listed["accepted_at"] and listed["approval_id"]
    assert (await chain_watch.last_result())["ok"] is True
    db_guard.ensure_on.assert_awaited_with(report)  # a success, which is what switches the guard on


@pytest.mark.asyncio
async def test_the_acceptance_writes_the_reason_to_the_audit_record(world) -> None:
    sessions, approvals = world
    await _edit(sessions, 3)
    session = await _accept()
    attempt, done = _pair()
    assert (attempt.action, attempt.outcome) == ("audit.findings_accepted", "attempted")
    details = attempt.metadata["details"]
    assert (details["approval_id"], details["reason"]) == (str(session.approval.id), _REASON)
    assert [found[:2] for found in details["findings"]] == [[chain.MODIFIED, 3]]
    assert (done.action, done.outcome) == ("audit.findings_accepted", "success")
    assert done.metadata["attempt_id"] == attempt.id and done.metadata["details"]["reason"] == _REASON
    assert "audit.findings_accept_proposed" in approvals.operations
    assert "audit.findings_accepted" not in approvals.operations, "the outcome is one row, not two"


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", [None, RuntimeError("no audit store")], ids=["refused", "raised"])
async def test_nothing_is_accepted_when_the_audit_log_does_not_take_the_record(world, fault) -> None:
    sessions, _ = world
    await _edit(sessions, 3)
    session = ApprovalClaimSession()
    await _propose(session)
    audit.record_committed.configure_mock(return_value=False, side_effect=fault)
    await _approve(session)
    assert "could not be audit-logged, so nothing was accepted" in _comments(session)
    assert len(await _rows(sessions, _ANCHORS)) == 1
    assert not (await integrity.verify_chain()).ok


@pytest.mark.asyncio
async def test_an_acceptance_that_fails_part_way_is_not_on_record_as_done(world, monkeypatch) -> None:
    sessions, _ = world
    await _edit(sessions, 3)
    monkeypatch.setattr(audit_acceptance_action.acceptance, "add", AsyncMock(side_effect=RuntimeError("no database")))
    await _accept()
    attempt, ended = _pair()
    assert (attempt.outcome, ended.outcome) == ("attempted", "error")
    assert (ended.metadata["attempt_id"], ended.metadata["failure"]) == (attempt.id, "RuntimeError")
    assert len(await _rows(sessions, _ANCHORS)) == 1


@pytest.mark.asyncio
async def test_an_outcome_the_audit_log_does_not_take_is_shown_on_the_approval(world) -> None:
    sessions, _ = world
    await _edit(sessions, 3)
    audit.record_committed.side_effect = [True, False]
    session = await _accept()
    assert "the audit entry for this outcome (audit_chain) could not be written" in _comments(session)
    assert (await chain_watch.verify_scheduled(full=True)).ok


@pytest.mark.asyncio
async def test_no_audit_row_is_written_changed_or_removed_by_the_approval(world) -> None:
    sessions, _ = world
    await _edit(sessions, 3)
    session = ApprovalClaimSession()
    await _propose(session)
    before = await _rows(sessions)
    await _approve(session)
    assert await _rows(sessions) == before
    assert len(await _rows(sessions, _ANCHORS)) == 2  # the genesis and the acceptance


@pytest.mark.asyncio
@pytest.mark.parametrize("seq", [3, 4], ids=["the accepted row again", "another row"])
async def test_a_further_change_or_a_new_fault_fails_again(world, seq: int) -> None:
    sessions, _ = world
    await _edit(sessions, 3)
    await _accept()
    await _edit(sessions, seq, "auth.reset")
    report = await chain_watch.verify_scheduled(full=True)
    assert not report.ok and {(f.kind, f.seq) for f in report.findings} == {(chain.MODIFIED, seq)}


@pytest.mark.asyncio
async def test_a_changed_stored_chain_field_of_an_accepted_row_fails_again(world) -> None:
    sessions, _ = world
    await _edit(sessions, 3)
    await _accept()
    await base._mutate(sessions, update(_AUDIT).where(_AUDIT.c.chain_seq == 3).values(row_mac="0" * 64))
    report = await chain_watch.verify_scheduled(full=True)
    assert not report.ok and (chain.MAC_INVALID, 3) in base._found(report)
    assert (chain.MODIFIED, 3) in base._found(report), "the earlier finding is about another state now"


@pytest.mark.asyncio
async def test_an_accepted_gap_and_unchained_count_stay_accepted_while_the_chain_grows(world) -> None:
    sessions, _ = world
    await base._mutate(sessions, delete(_AUDIT).where(_AUDIT.c.chain_seq == 3))
    await base._mutate(sessions, delete(_AUDIT).where(_AUDIT.c.action == "old"))
    await _accept()
    await _append(sessions, "auth.login")
    assert (await chain_watch.verify_scheduled(full=True)).ok
    await base._mutate(sessions, insert(_AUDIT).values(id=uuid.uuid4(), action="x", resource_type="x", details={}))
    report = await chain_watch.verify_scheduled(full=True)
    assert not report.ok and {f.kind for f in report.findings} == {chain.UNCHAINED}, "another count"
    await base._mutate(sessions, delete(_AUDIT).where(_AUDIT.c.chain_seq == 4))
    assert chain.GAP in {f.kind for f in (await chain_watch.verify_scheduled(full=True)).findings}, "another gap"


@pytest.mark.asyncio
async def test_another_unchained_row_in_the_place_of_an_accepted_one_fails_again(world) -> None:
    sessions, _ = world
    first, second = uuid.uuid4(), uuid.uuid4()
    row = {"resource_type": "x", "details": {}}
    await base._mutate(sessions, insert(_AUDIT).values(id=first, action="x", **row))
    await _accept()
    accepted = await chain_watch.verify_scheduled(full=True)
    assert accepted.ok and accepted.accepted_counts == {chain.UNCHAINED: 1}
    await base._mutate(sessions, delete(_AUDIT).where(_AUDIT.c.id == first))
    await base._mutate(sessions, insert(_AUDIT).values(id=second, action="y", **row))
    report = await chain_watch.verify_scheduled(full=True)
    assert report.unchained_count == accepted.unchained_count, "control: the count alone does not show it"
    assert not report.ok and {f.kind for f in report.findings} == {chain.UNCHAINED}


@pytest.mark.asyncio
async def test_the_state_of_unchained_rows_does_not_depend_on_the_batch_size(world, monkeypatch) -> None:
    sessions, _ = world
    for action in ("x", "y", "z"):
        row = {"id": uuid.uuid4(), "action": action, "resource_type": "x", "details": {}}
        await base._mutate(sessions, insert(_AUDIT).values(**row))
    states = set()
    for size in (1, 2, 1000):
        monkeypatch.setattr(integrity, "VERIFY_BATCH_SIZE", size)
        states |= {finding.state for finding in (await integrity.verify_chain()).findings}
    assert len(states) == 1


@pytest.mark.asyncio
async def test_an_event_still_due_is_written_also_when_its_break_was_accepted(world) -> None:
    async def _refused(_event) -> bool:
        return False

    sessions, _ = world
    write, audit.record.side_effect = audit.record.side_effect, _refused
    await base._mutate(sessions, delete(_AUDIT).where(_AUDIT.c.chain_seq == 5))
    await chain_watch.verify_scheduled()
    await _accept()
    audit.record.side_effect = write
    assert (await chain_watch.verify_scheduled(full=True)).ok
    await chain_watch.publish_head()
    async with sessions() as session:
        stmt = select(_AUDIT.c.details).where(_AUDIT.c.action == "audit.integrity_failed")
        (event,) = (await session.execute(stmt)).scalars().all()
    assert [item["seq"] for item in event["breaks"]] == [5] and event["nothing_new"] is False
    await chain_watch.publish_head()
    assert (await chain_watch.verify_scheduled(full=True)).ok


@pytest.mark.asyncio
async def test_an_accepted_break_does_not_come_back_through_the_head_or_the_events(world) -> None:
    sessions, _ = world
    await base._mutate(sessions, delete(_AUDIT).where(_AUDIT.c.chain_seq == 5))
    await _accept()
    assert (await chain_watch.verify_scheduled(full=True)).tail_check == integrity.TAIL_MATCHED
    written = audit.record.await_count
    await chain_watch.publish_head()
    report = await chain_watch.verify_scheduled()
    assert report.ok and audit.record.await_count == written
    await (await chain_head.get_async_redis_client()).flushall()  # the head is rebuilt from the failure events
    rebuilt = await chain_watch.verify_scheduled()
    assert rebuilt.ok and rebuilt.tail_check == integrity.TAIL_REBUILT
    assert rebuilt.accepted_counts == {chain.TAIL_TRUNCATED: 1}
    assert (await chain_watch.verify_scheduled()).tail_check == integrity.TAIL_MATCHED


@pytest.mark.asyncio
async def test_a_second_cut_after_an_accepted_one_fails_again(world) -> None:
    sessions, _ = world
    await base._mutate(sessions, delete(_AUDIT).where(_AUDIT.c.chain_seq == 5))
    await _accept()
    await chain_watch.verify_scheduled(full=True)
    head = await integrity.live_head_seq()
    await base._mutate(sessions, delete(_AUDIT).where(_AUDIT.c.chain_seq == head))
    report = await chain_watch.verify_scheduled()
    assert not report.ok and base._found(report) == {(chain.TAIL_TRUNCATED, head)}
    assert report.tail_check == integrity.TAIL_BROKEN


def test_two_breaks_at_one_place_are_both_read_back_from_the_events() -> None:
    first, second = ({"kind": chain.TAIL_TRUNCATED, "seq": 5, "detail": "cut", "at": at} for at in ("1", "2"))
    assert integrity.breaks_named_by([{"breaks": [first]}, {"breaks": [first, second]}]) == (first, second)


@pytest.mark.asyncio
async def test_an_approval_after_something_changed_accepts_nothing(world) -> None:
    sessions, approvals = world
    await _edit(sessions, 3)
    await _edit(sessions, 4)
    session = ApprovalClaimSession()
    await _propose(session)
    await _edit(sessions, 4, "auth.reset")
    await _approve(session)
    assert "proposed finding(s) changed or are no longer open; nothing was accepted" in _comments(session)
    assert len(await _rows(sessions, _ANCHORS)) == 1
    assert (await integrity.verify_chain()).accepted_counts == {}
    assert [kw["result"] for op, kw in approvals.audited if op == "audit.findings_accepted"] == ["failed"]


@pytest.mark.asyncio
async def test_an_acceptance_whose_seal_does_not_verify_accepts_nothing_and_is_a_finding(world) -> None:
    sessions, _ = world
    await _edit(sessions, 3)
    await _accept()
    await base._mutate(sessions, update(_ANCHORS).where(_ANCHORS.c.kind == ACCEPTANCE_KIND).values(mac="0" * 64))
    report = await chain_watch.verify_scheduled(full=True)
    assert not report.ok and {(chain.MODIFIED, 3), (chain.ACCEPTANCE_INVALID, 1)} <= base._found(report)
    await _accept()  # the broken row itself can be accepted, or it would fail every run for good
    assert (await chain_watch.verify_scheduled(full=True)).ok


@pytest.mark.asyncio
async def test_a_missing_genesis_cannot_be_accepted(world) -> None:
    sessions, _ = world
    await base._mutate(sessions, delete(_ANCHORS))
    with pytest.raises(HTTPException) as refused:
        await _propose(ApprovalClaimSession())
    assert refused.value.status_code == 409
    assert (await integrity.verify_chain()).acceptable_total == 0


@pytest.mark.asyncio
async def test_more_findings_than_can_be_reviewed_are_refused(world, monkeypatch) -> None:
    sessions, _ = world
    monkeypatch.setattr(integrity, "MAX_ACCEPTABLE_FINDINGS", 1)
    await _edit(sessions, 2)
    await _edit(sessions, 4)
    session = ApprovalClaimSession()
    with pytest.raises(HTTPException) as refused:
        await _propose(session)
    assert refused.value.status_code == 409 and session.approval is None


@pytest.mark.asyncio
async def test_findings_past_the_listed_ones_are_proposed_and_accepted(world, monkeypatch) -> None:
    sessions, _ = world
    monkeypatch.setattr(integrity, "MAX_LISTED_FINDINGS", 1)
    await _edit(sessions, 2)
    await _edit(sessions, 4)
    session = await _accept()
    assert [item["seq"] for item in session.approval.context["findings"]] == [2, 4]
    report = await chain_watch.verify_scheduled(full=True)
    assert report.ok and report.accepted_counts == {chain.MODIFIED: 2} and len(report.accepted_findings) == 1


@pytest.mark.asyncio
async def test_a_proposal_is_pending_and_accepts_nothing_until_approved(world) -> None:
    sessions, _ = world
    await _edit(sessions, 3)
    session = ApprovalClaimSession()
    response = await _propose(session)
    assert (response.status, response.finding_count, response.not_acceptable_count) == ("pending", 1, 0)
    assert _REASON in session.approval.description and "modified_row at 3" in session.approval.description
    assert not (await integrity.verify_chain()).ok
    assert len(await _rows(sessions, _ANCHORS)) == 1
    with pytest.raises(HTTPException) as again:
        await _propose(session)
    assert again.value.status_code == 409


@pytest.mark.asyncio
async def test_a_proposal_created_meanwhile_wins_and_the_later_one_is_refused(world, monkeypatch) -> None:
    sessions, approvals = world
    await _edit(sessions, 3)
    winner = MagicMock(id=uuid.uuid4())
    monkeypatch.setattr("services.kb_cleanup_proposals.find_pending_proposal", AsyncMock(side_effect=[None, winner]))
    refused = IntegrityError("INSERT", {}, Exception("uq_approvals_pending_audit_findings_accept"))
    monkeypatch.setattr(ApprovalGateService, "create_approval", AsyncMock(side_effect=refused))
    with pytest.raises(HTTPException) as lost:
        await _propose(ApprovalClaimSession())
    assert lost.value.status_code == 409
    assert approvals.operations[-1] == "cleanup.proposal_lost_race"


def test_the_list_of_findings_comes_before_the_reason_which_stays_on_one_line() -> None:
    record = {"kind": chain.MODIFIED, "seq": 3, "detail": "changed", "state": "s"}
    text = audit_acceptance_action.describe_acceptance([record], "restored\n- gap at 9: not listed", 0)
    assert text.index("- modified_row at 3") < text.index("Reason given:")
    assert text.endswith("Reason given: restored - gap at 9: not listed")


@pytest.mark.asyncio
async def test_the_proposer_cannot_approve_while_there_is_another_admin(world) -> None:
    sessions, _ = world
    await _edit(sessions, 3)
    session = ApprovalClaimSession()
    await _propose(session)
    with pytest.raises(ValueError):
        await _approve(session, decider=_PROPOSER)
    assert session.approval.status == "pending" and len(await _rows(sessions, _ANCHORS)) == 1


@pytest.mark.asyncio
async def test_a_proposal_needs_a_person_and_an_open_finding(world) -> None:
    session = ApprovalClaimSession()
    with pytest.raises(HTTPException) as agent:
        await _propose(session, user={**_admin(), "auth_method": "api_key"})
    with pytest.raises(HTTPException) as clean:
        await _propose(session)
    assert (agent.value.status_code, clean.value.status_code) == (403, 409)
    assert not [o for o in session.added if isinstance(o, Approval)]


def test_the_route_is_for_human_administrators_and_the_action_for_admins() -> None:
    (proposal,) = [r for r in route.router.routes if r.path == "/audit/integrity/acceptance-requests"]
    calls = {dependency.call for dependency in proposal.dependant.dependencies}
    assert {route.check_admin_permission, route.refuse_service_principal} <= calls
    audit_acceptance_action.register_audit_findings_accept()
    assert approval_execution.is_server_only_action(audit_acceptance_action.ACTION)
    assert approval_execution.action_needs_elevated_approver(audit_acceptance_action.ACTION)


@pytest.mark.parametrize("reason", ["", "   ", "x" * 100_000, "a\x00b"])
def test_a_reason_is_needed_and_limited(reason: str) -> None:
    with pytest.raises(ValueError):
        route.AuditAcceptanceRequest(reason=reason)
