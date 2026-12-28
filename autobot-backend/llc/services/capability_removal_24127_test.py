# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A terminated agent leaves the capability search of its company, and nothing brings it back (#24127)."""

from __future__ import annotations

import asyncio
import uuid
from typing import AsyncIterator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from llc.kb import capability_indexer
from llc.kb.capability_indexer import AgentCapabilityIndexer
from llc.models.enums import ActivityEventType
from llc.services import capability_index
from llc.services.activity_log import LLCActivityLogService
from llc.services.after_commit import after_commit_tasks
from llc.services.controls_service import ControlsService
from testkit.fake_async_session import FakeAsyncSession

_COMPANY = str(uuid.uuid4())
#: The real removal: ``llc/conftest.py`` takes it out of every test.
_run_removal = capability_index._remove
_COLUMNS = (
    "company_id, agent_id, name, title, org_role, capabilities, reports_to, status, pause_reason, paused_at TIMESTAMP"
)


@pytest_asyncio.fixture
async def session() -> AsyncIterator[AsyncSession]:
    engine = create_async_engine(  # canonical: ignore py-adhoc-db-engine (test-local engine)
        "sqlite+aiosqlite:///:memory:"
    )
    factory = async_sessionmaker(engine, class_=AsyncSession)  # canonical: ignore py-adhoc-db-engine (test-local)
    async with factory() as opened:
        await opened.execute(sa.text(f"CREATE TABLE agent_org_nodes ({_COLUMNS})"))
        await opened.commit()
        await opened.execute(sa.text("SELECT 1"))  # begins the transaction the queue follows
        yield opened
    await engine.dispose()


@pytest.fixture
def removed(monkeypatch) -> AsyncMock:
    """The removal itself, recorded instead of done."""
    run = AsyncMock()
    monkeypatch.setattr(capability_index, "_remove", run)
    return run


async def _terminate(session: AsyncSession) -> None:
    service = ControlsService(activity_log=AsyncMock(spec=LLCActivityLogService))
    row = {"id": uuid.uuid4(), "status": "available"}
    with (
        patch.object(service, "_get_agent_row", AsyncMock(return_value=row)),
        patch.object(service, "_set_redis_flag", AsyncMock()),
    ):
        await service.terminate_agent(session, _COMPANY, "a", "someone")


async def _finish_tasks() -> None:
    await asyncio.gather(*list(after_commit_tasks))


@pytest.mark.asyncio
async def test_a_terminated_agent_leaves_the_search_after_the_commit(session, removed) -> None:
    await _terminate(session)
    await _finish_tasks()
    removed.assert_not_called()
    await session.commit()
    await _finish_tasks()
    removed.assert_awaited_once_with("a", _COMPANY)


@pytest.mark.asyncio
async def test_a_termination_that_is_rolled_back_leaves_the_agent_in_the_search(session, removed) -> None:
    await _terminate(session)
    await session.rollback()
    await session.execute(sa.text("SELECT 1"))
    await session.commit()
    await _finish_tasks()
    removed.assert_not_called()


@pytest.mark.asyncio
async def test_a_removal_that_fails_reaches_the_activity_log_of_the_company() -> None:
    row = AsyncMock()
    with (
        patch.object(AgentCapabilityIndexer, "remove", AsyncMock(side_effect=ConnectionError("store down"))),
        patch("user_management.database.get_async_session_factory", return_value=MagicMock()),
        patch.object(capability_index, "async_session_scope", return_value=FakeAsyncSession()),
        patch.object(capability_index.LLCActivityLogService, "record", row),
    ):
        await _run_removal("a", _COMPANY)
    said = row.await_args.kwargs
    assert said["company_id"] == said["entity_id"] == _COMPANY
    assert said["event_type"] is ActivityEventType.AGENT_CAPABILITY_INDEX_FAILED
    assert said["metadata"] == {"agent_ids": ["a"], "reason": "ConnectionError", "step": "removal"}


@pytest.mark.asyncio
async def test_a_terminated_agent_is_not_indexed_again(session, monkeypatch) -> None:
    """The query runs on real rows: one agent works, one is terminated, and one never got a status."""
    insert = sa.text("INSERT INTO agent_org_nodes (company_id, agent_id, name, status) VALUES (:c, :a, :a, :s)")
    insert = insert.bindparams(sa.bindparam("c", uuid.UUID(_COMPANY), sa.Uuid()))
    for agent_id, status in (("works", "available"), ("gone", "terminated"), ("old", None)):
        await session.execute(insert, {"a": agent_id, "s": status})
    opened = MagicMock()
    opened.return_value.__aenter__ = AsyncMock(return_value=session)
    opened.return_value.__aexit__ = AsyncMock(return_value=False)
    monkeypatch.setattr("user_management.database.get_async_session_factory", lambda: opened)
    rows = await capability_indexer._fetch_agent_rows(["works", "gone", "old"], _COMPANY)
    assert sorted(row["agent_id"] for row in rows) == ["old", "works"]
