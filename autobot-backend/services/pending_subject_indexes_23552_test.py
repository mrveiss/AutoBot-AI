# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Revision 20270101_145: one pending proposal per subject, and what each proposer does with the loser (#23552).

The real proposers, helper and approval services run on a SQLite ``approvals`` table whose indexes are the ones
the migration builds. "Two sessions" is made by hiding the first proposal from the second one's duplicate read.
"""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles

from llc import approval_indexes as company_os
from migrations.baseline import INDEX_MARKERS
from migrations.pending_unique import pending_where
from models import approval as model
from models.approval import Approval, ApprovalComment, ApprovalStatus, ApprovalType, TaskApprovalLink
from testkit.pending_index_upgrade import load_revision, run_upgrade

_NAME = "20270101_145_approvals_pending_per_subject_unique.py"
_COMPANY = uuid.UUID(int=7)
_PLANLESS = {"scope_id": "s", "action_key": "k", "line": "ask"}
#: index -> (context of one subject, context of another, company id)
_SUBJECTS = {
    "uq_approvals_pending_provider_key_env_migration": ({"scope": "all"}, None, None),
    "uq_approvals_pending_legacy_transcript_delete": ({"session_id": "a"}, {"session_id": "b"}, None),
    "uq_approvals_pending_collection_space_stamp": ({"collection": "a"}, {"collection": "b"}, None),
    "uq_approvals_pending_project_backfill": ({"company_id": "a"}, {"company_id": "b"}, None),
    "uq_approvals_pending_ai_line_change": (_PLANLESS, {**_PLANLESS, "plan_ref": "p"}, None),
    "uq_approvals_pending_code_source_removal_retry": ({}, None, _COMPANY),
    "uq_approvals_pending_attachment_orphan_files": ({}, None, None),
    "uq_approvals_pending_code_index_legacy_removal": ({"collection": "a"}, {"collection": "b"}, None),
}


@compiles(JSONB, "sqlite")
def _jsonb_as_json(element, compiler, **kw):
    return "JSON"


def _migration():
    return load_revision(_NAME)


@pytest_asyncio.fixture
async def sessions(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'a.db'}")  # canonical: ignore py-adhoc-db-engine
    async with engine.begin() as conn:
        for table in (Approval, ApprovalComment, TaskApprovalLink):
            await conn.run_sync(table.__table__.create)
        await conn.run_sync(lambda sync: run_upgrade(_migration(), sync, monkeypatch))
    factory = async_sessionmaker(engine, expire_on_commit=False)  # canonical: ignore py-adhoc-db-engine
    monkeypatch.setattr("user_management.database.get_async_session_factory", lambda: factory)
    monkeypatch.setattr("events.bus.publish_event", AsyncMock())
    yield factory
    await engine.dispose()


def _row(context: dict, company_id=None, status=ApprovalStatus.PENDING) -> Approval:
    return Approval(
        title="t",
        approval_type=ApprovalType.DESTRUCTIVE_ACTION.value,
        status=status.value,
        requested_by_agent="agent",
        context=context,
        company_id=company_id,
    )


async def _add(factory, row: Approval) -> None:
    async with factory() as db:
        db.add(row)
        await db.commit()


async def _rows(factory) -> list[Approval]:
    async with factory() as db:
        return list((await db.execute(select(Approval))).scalars().all())


def _full_context(index: str, context: dict) -> dict:
    mod = _migration()
    field, value = next((field, value) for name, field, value, _keys in mod._INDEXES if name == index)
    return {**context, field: value}


def test_the_revision_is_chained_and_each_index_is_a_baseline_marker() -> None:
    mod = _migration()
    assert (mod.revision, mod.down_revision) == ("20270101_145", "20270101_144")
    assert INDEX_MARKERS["20270101_145"] == tuple(("approvals", name) for name, *_ in mod._INDEXES)
    assert {name for name, *_ in mod._INDEXES} == set(_SUBJECTS)


def _declared_key(expression) -> str:
    compiled = expression.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    return str(compiled).replace("approvals.", "").replace("CAST(company_id AS TEXT)", "company_id::text")


def test_the_model_declares_what_the_migration_builds() -> None:
    indexes = {index.name: index for index in Approval.__table__.indexes}
    for name, field, value, keys in _migration()._INDEXES:
        assert model.PENDING_SUBJECT_INDEXES[name][0] == pending_where(value, field)
        assert indexes[name].unique is True
        declared = [_declared_key(expression).strip("()") for expression in model.PENDING_SUBJECT_INDEXES[name][1]]
        assert declared == [key[1:-1].strip("()") for key in keys]


def test_company_os_declares_its_own_four_against_the_base_table() -> None:
    assert {name for name, *_ in company_os.SUBJECTS} == {
        "uq_approvals_pending_project_backfill",
        "uq_approvals_pending_ai_line_change",
        "uq_approvals_pending_code_source_removal_retry",
        "uq_approvals_pending_attachment_orphan_files",
    }
    assert {name for name, *_ in company_os.SUBJECTS} <= {index.name for index in Approval.__table__.indexes}


@pytest.mark.parametrize("index", list(_SUBJECTS))
async def test_one_pending_row_per_subject_and_a_decided_one_does_not_block(sessions, index) -> None:
    one, other, company_id = _SUBJECTS[index]
    context = _full_context(index, one)
    await _add(sessions, _row(context, company_id, ApprovalStatus.REJECTED))
    await _add(sessions, _row(context, company_id))
    with pytest.raises(IntegrityError):
        await _add(sessions, _row(context, company_id))
    if other is not None:
        await _add(sessions, _row(_full_context(index, other), company_id))
    if company_id is not None:
        await _add(sessions, _row(context, uuid.UUID(int=8)))


def _blind_once(monkeypatch) -> None:
    """The next read returns, then misses what it would have found had it run after the other proposer's commit."""
    real_execute = AsyncSession.execute
    left = [1]

    async def execute(self, statement, *args, **kwargs):
        if left and getattr(statement, "is_select", False):
            left.pop()
            statement = statement.where(text("1 = 0"))
        return await real_execute(self, statement, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "execute", execute)


async def test_another_requesters_row_does_not_block_the_orphan_sweep(sessions) -> None:
    context = _full_context("uq_approvals_pending_attachment_orphan_files", {})
    theirs = _row(context)
    theirs.requested_by_agent = "user:someone"
    await _add(sessions, theirs)
    await _add(sessions, _row(context))

    assert len(await _rows(sessions)) == 2


async def test_two_sessions_filing_a_backfill_leave_one_row(sessions, monkeypatch) -> None:
    from services.project_backfill_proposal import propose_project_backfill

    first = await propose_project_backfill(company_id=_COMPANY, requested_by="a", preview={"missing": 1})
    _blind_once(monkeypatch)
    second = await propose_project_backfill(company_id=_COMPANY, requested_by="b", preview={"missing": 2})

    assert second.id == first.id and len(await _rows(sessions)) == 1
    assert second.context["preview"] == {"missing": 2}


async def test_two_runs_proposing_the_legacy_removal_leave_one_row(sessions, monkeypatch) -> None:
    from api.codebase_analytics import collection_retirement, legacy_removal

    client = SimpleNamespace(get_collection_or_none=AsyncMock(return_value=object()))
    holdings = collection_retirement.LegacyHoldings(ids=frozenset(), registered=frozenset(), folders=frozenset())
    monkeypatch.setattr(collection_retirement, "index_client", AsyncMock(return_value=client))
    monkeypatch.setattr(collection_retirement, "legacy_holdings", AsyncMock(return_value=holdings))
    assert await legacy_removal.propose_legacy_removal() is not None
    _blind_once(monkeypatch)

    assert await legacy_removal.propose_legacy_removal() is None
    assert len(await _rows(sessions)) == 1


async def test_two_sessions_filing_a_line_change_leave_one_row(sessions, monkeypatch) -> None:
    from autobot_shared.ai_lines import SCOPE_COMPANY, AiLine, LineScope
    from services import ai_line_change_proposal as proposal

    monkeypatch.setattr(proposal, "get_async_session_factory", lambda: sessions)
    monkeypatch.setattr(proposal, "normalise_key", lambda key: key)
    ask = {"scope": LineScope(SCOPE_COMPANY, _COMPANY), "key": "k", "line": list(AiLine)[0], "requested_by": "a"}
    first = await proposal.propose_line_change(**ask)
    _blind_once(monkeypatch)
    second = await proposal.propose_line_change(**ask)

    assert second.id == first.id and len(await _rows(sessions)) == 1


async def test_two_sessions_filing_a_stamp_leave_one_row(sessions, monkeypatch) -> None:
    from services.knowledge import collection_space_proposal as proposal

    monkeypatch.setattr(proposal, "get_async_session_factory", lambda: sessions)
    assert await proposal.propose_stamp("docs", "m", 768) is True
    _blind_once(monkeypatch)
    assert await proposal.propose_stamp("docs", "m", 768) is True

    assert len(await _rows(sessions)) == 1


def _misses_once(found: list):
    """A duplicate read that misses on its second call, then reads *found* again."""
    calls = []

    async def read(*_args):
        calls.append(1)
        return None if len(calls) <= 2 else found[0]

    return read


async def test_two_sessions_filing_a_transcript_disposal_leave_one_row(sessions, monkeypatch) -> None:
    from api import legacy_transcript_disposal as disposal

    found: list = []
    monkeypatch.setattr(disposal, "_pending_proposal_id", _misses_once(found))
    found.append(await disposal.propose_transcript_disposal("s1", "a", "why"))

    assert await disposal.propose_transcript_disposal("s1", "b", "why") == found[0]
    assert len(await _rows(sessions)) == 1


async def test_two_sessions_proposing_a_key_migration_leave_one_row(sessions, monkeypatch) -> None:
    from api import admin_provider_key_migration as api
    from services import kb_cleanup_proposals

    found: list = []
    monkeypatch.setattr(api, "migratable_names", AsyncMock(return_value=["NAME_A"]))
    monkeypatch.setattr(api, "record_cleanup_proposed", AsyncMock())
    monkeypatch.setattr(kb_cleanup_proposals, "audit_log", AsyncMock(return_value=True))
    monkeypatch.setattr(kb_cleanup_proposals, "find_pending_proposal", _misses_once(found))
    async with sessions() as db:
        first = await api.propose_provider_key_migration({"user_id": str(uuid.uuid4())}, db)
    found.append((await _rows(sessions))[0])
    async with sessions() as db:
        second = await api.propose_provider_key_migration({"user_id": str(uuid.uuid4())}, db)

    assert second.approval_id == first.approval_id and len(await _rows(sessions)) == 1


async def test_a_lost_removal_retry_keeps_the_callers_other_changes(sessions, monkeypatch) -> None:
    from llc.services import code_source_removal as removal

    entry = SimpleNamespace(id=uuid.uuid4(), project_id=uuid.uuid4(), code_source_id="c", last_error="E")
    monkeypatch.setattr(removal, "_proposable_by_company", AsyncMock(return_value={_COMPANY: [entry]}))
    monkeypatch.setattr(removal, "_companies_awaiting_review", AsyncMock(return_value=set()))
    monkeypatch.setattr("llc.services.approval.record_approval_event", AsyncMock())
    async with sessions() as db:
        assert len(await removal.propose_stuck(db)) == 1
        await db.commit()
    async with sessions() as db:
        db.add(_row({"action": "unrelated"}))
        await db.flush()
        assert await removal.propose_stuck(db) == []
        await db.commit()

    assert sorted(r.context["action"] for r in await _rows(sessions)) == [removal.ACTION, "unrelated"]


async def test_a_lost_orphan_file_proposal_is_counted_as_pending(sessions, monkeypatch, tmp_path) -> None:
    from llc.services import attachment_orphans as orphans

    monkeypatch.setattr(orphans, "_proposals", AsyncMock(return_value=[]))
    monkeypatch.setattr(orphans, "find_orphan_files", AsyncMock(return_value=(["f"], False)))
    monkeypatch.setattr("llc.services.approval.record_approval_event", AsyncMock())
    async with sessions() as db:
        await orphans.propose_orphan_files(db, tmp_path)
        await db.commit()
    async with sessions() as db:
        counts, approval = await orphans.propose_orphan_files(db, tmp_path)
        await db.commit()

    assert approval is None and counts == {"orphan_files": 1, "orphan_proposed": 0, "orphan_pending": 1}
    assert len(await _rows(sessions)) == 1


async def test_the_trigger_secret_audit_waits_for_another_one_before_it_reads_what_is_proposed(monkeypatch) -> None:
    """Its request names a changing set, so no index fits: the lock comes before the read (#23552)."""
    from services import trigger_secrets

    order: list[str] = []
    session = AsyncMock()

    async def locked(held_by, name):
        assert held_by is session
        order.append(name)

    async def covered(_session, _ids):
        order.append("read")
        return True

    monkeypatch.setattr("services.kb_approved_delete.the_only_proposer", locked)
    monkeypatch.setattr(trigger_secrets, "_already_covered", covered)
    monkeypatch.setattr(trigger_secrets, "find_plaintext_secret_trigger_ids", lambda _redis: ["t1"])

    assert await trigger_secrets.propose_plaintext_secret_rewrite(session, None) is None
    assert order == [trigger_secrets.PROPOSAL_KIND, "read"]
