# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for the KB write guard (GH#8598, #24059), against real company rows.

A company may write to its own knowledge base and to that of a company below it, and to no other. Where the chain of
parents cannot be read, the write is refused.
"""

import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from autobot_shared.testkit.statement_count import count_statements
from llc.kb import write_guard
from llc.kb.write_guard import assert_not_writing_to_ancestor_kb, is_company_below
from llc.tests import _e2e_harness  # noqa: F401  # JSONB on SQLite, and the models Organization relates to
from module_connections import KNOWLEDGE_ORGANIZATION_WRITE, connections
from user_management.models.organization import Organization

GRANDPARENT, PARENT, CHILD, SIBLING, DELETED, ORPHAN, LOOP_A, LOOP_B = (uuid.UUID(int=n) for n in range(1, 9))
#: company -> its parent
_COMPANIES = {
    GRANDPARENT: None,
    PARENT: GRANDPARENT,
    CHILD: PARENT,
    SIBLING: PARENT,
    DELETED: GRANDPARENT,
    ORPHAN: DELETED,
    LOOP_A: LOOP_B,
    LOOP_B: LOOP_A,
}


@pytest_asyncio.fixture
async def session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")  # canonical: ignore py-adhoc-db-engine (test-local)
    async with engine.begin() as conn:
        await conn.run_sync(Organization.__table__.create)
    async with AsyncSession(engine, expire_on_commit=False) as db:
        for company, parent in _COMPANIES.items():
            name = f"company-{company.int}"
            gone = datetime.now(timezone.utc) if company == DELETED else None
            db.add(Organization(id=company, name=name, slug=name, parent_org_id=parent, deleted_at=gone))
        await db.flush()
        yield db
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("requester", "target"),
    [
        (CHILD, CHILD),
        (PARENT, CHILD),
        (GRANDPARENT, CHILD),
        (None, PARENT),
        (CHILD, None),
    ],
    ids=["itself", "child", "from the top", "no requester", "no target"],
)
async def test_a_write_to_the_own_company_or_one_below_it_passes(session, requester, target):
    await assert_not_writing_to_ancestor_kb(requester and str(requester), target and str(target), session)


@pytest.mark.asyncio
async def test_two_spellings_of_one_company_are_the_same_company(session):
    """A deleted parent makes any walk up from this company a refusal, so passing shows that there was none."""
    await assert_not_writing_to_ancestor_kb(str(ORPHAN), ORPHAN.hex, session)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("requester", "target", "reason"),
    [
        (CHILD, PARENT, "only to its own"),
        (CHILD, GRANDPARENT, "only to its own"),
        (CHILD, SIBLING, "only to its own"),
        (LOOP_A, CHILD, "only to its own"),
        (LOOP_A, LOOP_B, "only to its own"),
        ("not-a-uuid", PARENT, "not valid"),
        (CHILD, "not-a-uuid", "not valid"),
        ("not-a-uuid", "not-a-uuid", "not valid"),
        ("not-a-uuid", None, "not valid"),
        (uuid.UUID(int=99), PARENT, "could not be verified"),
        (DELETED, SIBLING, "could not be verified"),
        (PARENT, ORPHAN, "could not be verified"),
        (CHILD, uuid.UUID(int=99), "could not be verified"),
        (CHILD, DELETED, "could not be verified"),
    ],
    ids=[
        "parent",
        "grandparent",
        "sibling",
        "unrelated",
        "parent in a cycle",
        "unreadable requester",
        "unreadable target",
        "the same unreadable id twice",
        "unreadable requester, no target",
        "requester does not exist",
        "requester is deleted",
        "a deleted company hides the target",
        "target does not exist",
        "target is deleted",
    ],
)
async def test_any_other_write_and_one_that_cannot_be_checked_is_refused(session, requester, target, reason):
    with pytest.raises(HTTPException) as refused:
        await assert_not_writing_to_ancestor_kb(str(requester), target and str(target), session)
    assert refused.value.status_code == 403
    assert reason in refused.value.detail


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("company", "named", "below"),
    [
        (PARENT, CHILD, True),
        (GRANDPARENT, CHILD, True),
        (CHILD, PARENT, False),
        (CHILD, SIBLING, False),
        (CHILD, LOOP_A, False),
        (LOOP_A, LOOP_B, False),
        (GRANDPARENT, DELETED, False),
        (GRANDPARENT, ORPHAN, False),
        (DELETED, ORPHAN, False),
        (PARENT, uuid.UUID(int=99), False),
        ("not-a-uuid", CHILD, False),
        (PARENT, "not-a-uuid", False),
    ],
)
async def test_the_knowledge_base_is_told_which_company_is_below(session, monkeypatch, company, named, below):
    """What Company OS answers at the connection point: a living company below the caller's, nothing else (#24050)."""

    @asynccontextmanager
    async def opened():
        yield session

    monkeypatch.setattr(write_guard, "get_async_session_factory", lambda: opened)
    assert await is_company_below(str(company), str(named)) is below
    assert connections.provider(KNOWLEDGE_ORGANIZATION_WRITE) is is_company_below


@pytest.mark.asyncio
async def test_the_chain_of_companies_is_read_in_one_statement(session):
    with count_statements(session.bind) as sent:
        assert await write_guard._is_below(session, GRANDPARENT, CHILD) is True

    assert len(sent) == 1


@pytest.mark.asyncio
async def test_a_database_that_does_not_answer_is_a_no(monkeypatch, caplog):
    """The route then refuses with 403; the log names the kind of error and not its text."""

    @asynccontextmanager
    async def unreachable():
        raise OSError("connection details")
        yield

    monkeypatch.setattr(write_guard, "get_async_session_factory", lambda: unreachable)
    with caplog.at_level("ERROR", logger=write_guard.logger.name):
        assert await is_company_below(str(PARENT), str(CHILD)) is False
    assert "OSError" in caplog.text and "connection details" not in caplog.text
