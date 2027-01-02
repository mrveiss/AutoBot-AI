# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The legacy CEO chat backfill as a proposer: file, approve, assign through the audited path (#16905, #17038).

The real classifier, proposer, approval gate service and dispatcher run on a real SQLite ``approvals`` table.
The chat store is a small in-memory double whose ``set_metadata_if_unset`` is the same compare-and-set the
route uses; the audit sink is a mock so the ``attempted`` / outcome rows can be read back.
"""

import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.ext.compiler import compiles

from models.approval import Approval, ApprovalComment, TaskApprovalLink
from services import approval_action_facts, approval_execution, chat_company_assignment_action, chat_company_proposals
from services.approval_gate_service import ApprovalGateService
from services.kb_cleanup_proposals import bounded_title
from testkit.approval_chain import approval_chain  # noqa: F401 -- fixture

pytestmark = pytest.mark.asyncio

_URL = "sqlite+aiosqlite:///:memory:"
CO_A = str(uuid.uuid4())
CO_B = str(uuid.uuid4())
DECIDER = uuid.uuid4()


@compiles(JSONB, "sqlite")
def _jsonb_as_json(element, compiler, **kw):
    return "JSON"


class _Chats:
    """The chat-store surface the proposer and the handler use."""

    def __init__(self, sessions):
        self.docs = {s["chatId"]: dict(s) for s in sessions}
        self.writes = []

    def _get_chats_directory(self):
        return "/nonexistent-chats-dir"

    async def list_sessions(self):
        return [doc for doc in self.docs.values() if not doc.get("unreadable")]

    async def list_session_ids(self):
        return [{"chatId": session_id} for session_id in self.docs]

    async def get_session(self, session_id):
        return self.docs.get(session_id)

    async def get_session_company(self, session_id):
        return self.docs[session_id].get("companyId")

    async def set_metadata_if_unset(self, session_id, key, value):
        if self.docs[session_id].get("companyId"):
            return False
        self.docs[session_id]["companyId"] = value
        self.writes.append((session_id, key, value))
        return True


def _chats():
    return _Chats(
        [
            {"chatId": "legacy-1", "name": f"CEO · {CO_A}"},
            {"chatId": "legacy-2", "name": f"CEO · {CO_B}"},
            {"chatId": "ordinary", "name": "holiday plans"},
            {"chatId": "fake-ceo", "name": f"CEO · {uuid.uuid4()}"},
            {"chatId": "tagged", "name": f"CEO · {CO_A}", "companyId": CO_A},
        ]
    )


@pytest.fixture
async def db():
    engine = create_async_engine(_URL)  # canonical: ignore py-adhoc-db-engine (in-memory test store)
    async with engine.begin() as conn:
        for model in (Approval, ApprovalComment, TaskApprovalLink):
            await conn.run_sync(model.__table__.create)
    async with AsyncSession(engine, expire_on_commit=False) as session:
        yield session
    await engine.dispose()


@pytest.fixture
def audit(approval_chain, monkeypatch, db):  # noqa: F811
    approval_chain.capture_audit("security.session_share_audit.audit_log")
    monkeypatch.setattr(
        "chat_history.session_scope_backfill.load_known_company_ids", AsyncMock(return_value={CO_A, CO_B})
    )
    factory = MagicMock()
    factory.return_value.__aenter__ = AsyncMock(return_value=db)
    factory.return_value.__aexit__ = AsyncMock(return_value=False)
    monkeypatch.setattr("user_management.database.get_async_session_factory", lambda: factory)
    monkeypatch.setattr("security.session_company.company_exists", AsyncMock(return_value=True))
    monkeypatch.setattr("api.session_events.publish_session_updated", AsyncMock())
    chat_company_assignment_action.register_chat_company_assignment_action()
    return approval_chain


@pytest.fixture
def chats(monkeypatch):
    store = _chats()
    monkeypatch.setattr("chat_history.ChatHistoryManager", lambda: store)
    return store


def _rows(audit):
    """The ``session.*`` audit rows: what the old sink (``session_share_audit.audit_log``) alone saw."""
    return [(operation, kw) for operation, kw in audit.audited if operation.startswith("session.")]


async def _approve(db, approval_id):
    gate = ApprovalGateService(db)
    approval = await gate.approve(uuid.UUID(approval_id), decided_by="alice", author_type="human", decider_id=DECIDER)
    return approval


async def _comments(db, approval_id):
    rows = await db.execute(select(ApprovalComment.body).where(ApprovalComment.approval_id == uuid.UUID(approval_id)))
    return list(rows.scalars().all())


async def test_files_one_proposal_per_legacy_ceo_chat_and_none_for_the_rest(db, audit, chats):
    result = await chat_company_proposals.propose_company_assignments(chats)
    assert result["scanned"] == 5 and result["taggable"] == 2 and len(result["proposed"]) == 2
    assert result["already_tagged"] == 1 and result["unclassified"] == 2
    rows = (await db.execute(select(Approval))).scalars().all()
    assert {(r.context["session_id"], r.context["company_id"]) for r in rows} == {
        ("legacy-1", CO_A),
        ("legacy-2", CO_B),
    }
    assert {r.status for r in rows} == {"pending"}


async def test_a_chat_that_cannot_be_read_is_counted_and_not_proposed(db, audit, chats):
    chats.docs["broken"] = {"chatId": "broken", "unreadable": True}
    result = await chat_company_proposals.propose_company_assignments(chats)
    assert result["scanned"] == 5 and result["unreadable"] == 1 and len(result["proposed"]) == 2


async def test_nothing_is_written_before_approval(db, audit, chats):
    await chat_company_proposals.propose_company_assignments(chats)
    assert chats.writes == []
    assert _rows(audit) == []
    assert all("companyId" not in chats.docs[s] for s in ("legacy-1", "legacy-2"))


async def test_a_rerun_does_not_duplicate_proposals(db, audit, chats):
    first = await chat_company_proposals.propose_company_assignments(chats)
    second = await chat_company_proposals.propose_company_assignments(chats)
    assert len(first["proposed"]) == 2 and second["proposed"] == [] and second["already_proposed"] == 2


async def test_approval_assigns_through_the_audited_path(db, audit, chats):
    created = (await chat_company_proposals.propose_company_assignments(chats))["proposed"]
    approved = await _approve(db, created[0])
    assert approved.status == "approved"
    assert len(chats.writes) == 1
    session_id, key, value = chats.writes[0]
    assert key == "company_id" and chats.docs[session_id]["companyId"] == value
    assert [kw["result"] for _, kw in _rows(audit)] == ["attempted", "success"]
    operation, attempted = _rows(audit)[0]
    assert operation == "session.company_assign" and attempted["durable"] is True
    assert attempted["user_id"] == str(DECIDER) and attempted["details"]["username"] == "alice"
    assert attempted["details"]["company_id"] == value
    other = {"legacy-1", "legacy-2"} - {session_id}
    assert all("companyId" not in chats.docs[s] for s in other)


async def test_rejection_is_a_no_op_and_stays_rejected_on_rerun(db, audit, chats):
    created = (await chat_company_proposals.propose_company_assignments(chats))["proposed"]
    await ApprovalGateService(db).reject(uuid.UUID(created[0]), decided_by="alice", author_type="human")
    assert chats.writes == [] and _rows(audit) == []
    again = await chat_company_proposals.propose_company_assignments(chats)
    assert again["proposed"] == []  # a denial is a person's decision and stays one


async def test_a_chat_tagged_in_the_meantime_cannot_be_approved(db, audit, chats):
    await chat_company_proposals.propose_company_assignments(chats)
    chats.docs["legacy-1"]["companyId"] = CO_B
    rows = (await db.execute(select(Approval))).scalars().all()
    target = next(str(r.id) for r in rows if r.context["session_id"] == "legacy-1")
    with pytest.raises(approval_execution.ActionBlocked) as refusal:
        await _approve(db, target)
    assert refusal.value.detail == {"blocked_reason": "chat_has_company"}
    assert chats.writes == [] and _rows(audit) == []


async def test_a_chat_that_has_the_approved_company_by_then_counts_as_done(db, audit, chats):
    await chat_company_proposals.propose_company_assignments(chats)
    rows = (await db.execute(select(Approval))).scalars().all()
    target = rows[0]
    chats.docs[target.context["session_id"]]["companyId"] = target.context["company_id"]
    approved = await _approve(db, str(target.id))
    assert approved.status == "approved" and chats.writes == [] and _rows(audit) == []
    said = await _comments(db, str(target.id))
    assert any("nothing changed" in body for body in said) and not any("did not complete" in body for body in said)


async def test_a_chat_tagged_after_the_check_is_stale_and_unchanged(db, audit, chats, monkeypatch):
    unchecked = approval_action_facts.ActionFacts(False, check=AsyncMock(return_value=None))
    monkeypatch.setitem(approval_action_facts.ACTION_FACTS, chat_company_assignment_action.ACTION, unchecked)
    created = (await chat_company_proposals.propose_company_assignments(chats))["proposed"]
    chats.docs["legacy-1"]["companyId"] = CO_B  # assigned by a person, e.g. through the Unassigned group
    rows = (await db.execute(select(Approval))).scalars().all()
    target = next(str(r.id) for r in rows if r.context["session_id"] == "legacy-1")
    await _approve(db, target)
    assert chats.docs["legacy-1"]["companyId"] == CO_B and chats.writes == []
    assert [kw["result"] for _, kw in _rows(audit)] == ["failed"]  # one durable failed row, no attempted row
    operation, failed = _rows(audit)[0]
    assert operation == "session.company_assign" and failed["durable"] is True
    assert failed["details"]["reason"] == "the chat already has a company"
    assert failed["user_id"] == str(DECIDER) and failed["resource"] == "legacy-1"
    assert any("Stale" in body for body in await _comments(db, target))
    assert created  # the other proposal is untouched and still pending


async def test_a_lost_race_at_write_time_is_recorded_failed_and_stale(db, audit, chats, monkeypatch):
    created = (await chat_company_proposals.propose_company_assignments(chats))["proposed"]
    monkeypatch.setattr(chat_company_assignment_action, "_stale_reason", AsyncMock(return_value=None))
    chats.docs["legacy-1"]["companyId"] = CO_B  # lands between the staleness check and the compare-and-set
    rows = (await db.execute(select(Approval))).scalars().all()
    target = next(str(r.id) for r in rows if r.context["session_id"] == "legacy-1")
    await _approve(db, target)
    assert [kw["result"] for _, kw in _rows(audit)] == ["attempted", "failed"]
    assert chats.writes == [] and chats.docs["legacy-1"]["companyId"] == CO_B
    assert created


async def test_the_action_is_server_only_and_admin_only(audit):
    assert approval_execution.is_server_only_action(chat_company_assignment_action.ACTION)
    assert approval_execution.action_needs_elevated_approver(chat_company_assignment_action.ACTION)


async def test_a_long_chat_name_is_bounded_to_the_title_column_and_kept_whole_in_the_description():
    limit = Approval.__table__.c.title.type.length
    short = bounded_title(f"{chat_company_proposals.TITLE_PREFIX}holiday")
    assert short == f"{chat_company_proposals.TITLE_PREFIX}holiday"
    long_title = bounded_title(f"{chat_company_proposals.TITLE_PREFIX}" + "x" * 240)
    assert len(long_title) == limit and long_title.startswith(chat_company_proposals.TITLE_PREFIX)
    assert long_title.endswith("…")


async def test_the_full_chat_name_is_in_the_description(db, audit):
    name = f"CEO · {CO_A}" + "y" * 240
    candidate = MagicMock(session_id="s", name="n", company_id=CO_A)
    candidate.name = name
    approval = await chat_company_proposals._propose_one(db, ApprovalGateService(db), candidate)
    assert len(approval.title) <= Approval.__table__.c.title.type.length and name in approval.description
