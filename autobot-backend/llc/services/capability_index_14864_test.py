# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Saving an agent does not wait for the capability search, and the search sees the saved agent (#14864)."""

from __future__ import annotations

import asyncio
import re
import uuid
from contextlib import contextmanager
from types import SimpleNamespace
from typing import AsyncIterator, Callable, Iterator, Sequence
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import asyncpg
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from llc.kb import capability_indexer
from llc.kb.capability_indexer import AgentCapabilityIndexer
from llc.models.activity import ActorType
from llc.models.enums import ActivityEventType
from llc.services import agent_hire_service, capability_index, company_ceo
from llc.services.after_commit import after_commit_tasks
from llc.services.agent_hire_service import HirePayload, insert_hired_agent
from llc.services.capability_index import index_after_commit
from llc.services.company_ceo import CompanyCEOService
from llc.services.portability import PortabilityService, TemplateImportError
from services.agent_org_service import AgentOrgService
from testkit.fake_async_session import FakeAsyncSession

_COMPANY = str(uuid.uuid4())
#: The real run: ``llc/conftest.py`` takes it out of every test.
_run_index = capability_index._index


@pytest_asyncio.fixture
async def session() -> AsyncIterator[AsyncSession]:
    engine = create_async_engine(  # canonical: ignore py-adhoc-db-engine (test-local engine)
        "sqlite+aiosqlite:///:memory:"
    )
    factory = async_sessionmaker(engine, class_=AsyncSession)  # canonical: ignore py-adhoc-db-engine (test-local)
    async with factory() as opened:
        await opened.execute(sa.text("SELECT 1"))  # begins the transaction the queue follows
        yield opened
    await engine.dispose()


@pytest.fixture
def indexed(monkeypatch) -> AsyncMock:
    """The indexing run itself, recorded instead of done."""
    run = AsyncMock()
    monkeypatch.setattr(capability_index, "_index", run)
    return run


async def _finish_tasks() -> None:
    await asyncio.gather(*list(after_commit_tasks))


@pytest.mark.asyncio
async def test_nothing_is_indexed_before_the_commit_and_one_run_follows_it(session, indexed) -> None:
    index_after_commit(session, ["a", "b"], _COMPANY)
    await _finish_tasks()
    indexed.assert_not_called()
    await session.commit()
    await _finish_tasks()
    indexed.assert_awaited_once_with(["a", "b"], _COMPANY)


@pytest.mark.asyncio
async def test_a_rollback_indexes_nothing(session, indexed) -> None:
    index_after_commit(session, ["a"], _COMPANY)
    await session.rollback()
    await session.execute(sa.text("SELECT 1"))
    await session.commit()
    await _finish_tasks()
    indexed.assert_not_called()


@pytest.mark.asyncio
async def test_the_commit_returns_while_the_index_is_still_being_written(session, monkeypatch) -> None:
    store_answers = asyncio.Event()
    written = []

    async def slow_run(agent_ids: list, company_id: str) -> None:
        await store_answers.wait()
        written.append((agent_ids, company_id))

    monkeypatch.setattr(capability_index, "_index", slow_run)
    index_after_commit(session, ["a"], _COMPANY)
    try:
        await asyncio.wait_for(session.commit(), timeout=10)  # a commit that waits for the index would never end
        assert written == []
    finally:
        store_answers.set()
    await _finish_tasks()
    assert written == [(["a"], _COMPANY)]


@pytest.mark.asyncio
async def test_no_agents_queue_nothing(session, indexed) -> None:
    index_after_commit(session, [], _COMPANY)
    await session.commit()
    await _finish_tasks()
    indexed.assert_not_called()


@pytest.mark.asyncio
async def test_a_failure_reaches_the_activity_log_of_the_company() -> None:
    row = AsyncMock()
    with (
        patch.object(AgentCapabilityIndexer, "index_many", AsyncMock(side_effect=ConnectionError("store down"))),
        patch("user_management.database.get_async_session_factory", return_value=MagicMock()),
        patch.object(capability_index, "async_session_scope", return_value=FakeAsyncSession()),
        patch.object(capability_index.LLCActivityLogService, "record", row),
    ):
        await _run_index(["a", "b"], _COMPANY)
    said = row.await_args.kwargs
    assert said["company_id"] == said["entity_id"] == _COMPANY
    assert said["event_type"] is ActivityEventType.AGENT_CAPABILITY_INDEX_FAILED
    assert (said["actor_type"], said["actor_id"]) == (ActorType.SYSTEM, None)
    assert said["metadata"] == {"agent_ids": ["a", "b"], "reason": "ConnectionError"}


@pytest.mark.asyncio
async def test_a_failure_that_cannot_be_recorded_is_logged_and_not_raised() -> None:
    with (
        patch.object(AgentCapabilityIndexer, "index_many", AsyncMock(side_effect=ConnectionError("store down"))),
        patch("user_management.database.get_async_session_factory", side_effect=ConnectionError("database down")),
        patch.object(capability_index, "logger") as log,
    ):
        await _run_index(["a"], _COMPANY)
    assert log.exception.call_count == 2


class _CountingStore:
    """A database and a vector store that count what they are asked."""

    def __init__(self, agents: int) -> None:
        self.names = [f"agent-{number}" for number in range(agents)]
        self.agent_ids = [f"new-{name}" for name in self.names]
        self.queries = self.lookups = self.writes = 0
        self.documents: dict[str, str] = {}
        self.kb = SimpleNamespace(_async_chroma_client=SimpleNamespace(get_or_create_collection=self._collection))

    async def rows(self, agent_ids: list, _company_id: str) -> list[dict]:
        self.queries += 1
        return [{"agent_id": found, "name": found, "capabilities": "audits"} for found in agent_ids]

    @contextmanager
    def in_use(self) -> Iterator[None]:
        with (
            patch("llc.kb.capability_indexer._fetch_agent_rows", self.rows),
            patch("llc.kb.capability_indexer.get_knowledge_base", AsyncMock(return_value=self.kb)),
        ):
            yield

    async def _collection(self, name: str, metadata: dict) -> SimpleNamespace:
        self.lookups += 1
        return SimpleNamespace(upsert=self._upsert)

    async def _upsert(self, ids: list, documents: list, metadatas: list) -> None:
        self.writes += 1
        self.documents.update(zip(ids, documents, strict=True))

    @property
    def round_trips(self) -> int:
        return self.queries + self.lookups + self.writes


@pytest.mark.asyncio
async def test_round_trips_of_a_forty_agent_import_one_by_one_and_together(session, monkeypatch) -> None:
    """The same forty agents, indexed one at a time as the import did it before, and by the import as it is now.

    One run makes four trips: it reads the agents, looks the collection up, writes the documents, and reads the agents
    again for one terminated in the meantime.
    """
    before, now = _CountingStore(40), _CountingStore(40)
    with before.in_use():
        for agent_id in before.agent_ids:
            await AgentCapabilityIndexer().index_many([agent_id], _COMPANY)
    monkeypatch.setattr(capability_index, "_index", _run_index)
    with now.in_use():
        await _import(index_after_commit, AsyncMock(), session, now.names)
        assert now.round_trips == 0
        await session.commit()
        await _finish_tasks()
    assert (before.round_trips, now.round_trips) == (160, 4)
    assert len(now.documents) == 40
    assert now.documents == before.documents


_THREE = ("one", "skipped", "two")


def _on_postgres(statement: sa.TextClause) -> str:
    """The SQL the production driver sends, with the type it gives each value."""
    return str(statement.compile(dialect=asyncpg.dialect(), compile_kwargs={"render_postcompile": True}))


@pytest.mark.asyncio
async def test_the_company_is_compared_as_a_uuid_when_agents_are_read() -> None:
    """A string is sent as VARCHAR, and PostgreSQL does not compare a UUID column with that: every run failed."""
    asked = FakeAsyncSession()
    asked.execute = AsyncMock(return_value=MagicMock())
    with patch("user_management.database.get_async_session_factory", return_value=lambda: asked):
        await capability_indexer._fetch_agent_rows(["a", "b"], _COMPANY)
    sql = _on_postgres(asked.execute.await_args.args[0])
    assert re.search(r"company_id = \$\d+::UUID", sql), sql
    assert "mgr.agent_id = aon.reports_to AND mgr.company_id = aon.company_id" in sql  # the manager is a colleague
    assert "aon.reports_to IN (" in sql  # a renamed manager is named in the documents of its direct reports


@pytest.mark.asyncio
async def test_a_companys_first_agent_is_queued_when_it_is_provisioned() -> None:
    """The default CEO of a new company, and of an import whose template brings none."""
    company, session = uuid.UUID(_COMPANY), FakeAsyncSession()
    service = CompanyCEOService()
    with (
        patch.object(service, "_find_default_agent", AsyncMock(return_value=None)),
        patch.object(company_ceo, "index_after_commit") as queue,
    ):
        agent = await service._get_or_create_default_agent(session, company)
    queue.assert_called_once_with(session, [agent.agent_id], company)


@pytest.mark.asyncio
async def test_the_company_is_compared_as_a_uuid_when_an_import_looks_for_taken_names() -> None:
    asked = AsyncMock(execute=AsyncMock(return_value=[("one",)]))
    assert await PortabilityService(asked)._agent_names_exist(["one"], uuid.UUID(_COMPANY)) == ["one"]
    sql = _on_postgres(asked.execute.await_args.args[0])
    assert re.search(r"company_id = \$\d+::UUID", sql), sql


async def _import(
    queue: Callable, goals: AsyncMock, session: "AsyncSession | None" = None, names: Sequence[str] = _THREE
) -> dict:
    async def lands(agent: dict, *_args: object, **_kwargs: object) -> "str | None":
        return None if agent["name"] == "skipped" else f"new-{agent['name']}"

    agents = [{"agent_id": name, "name": name, "reports_to": None} for name in names]
    with (
        patch.object(PortabilityService, "_validate_schema", return_value=None),
        patch.object(PortabilityService, "_resolve_or_create_company", AsyncMock(return_value=uuid.UUID(_COMPANY))),
        patch.object(PortabilityService, "_import_agent", side_effect=lands),
        patch.object(PortabilityService, "_import_goals", goals),
        patch.object(PortabilityService, "_import_work", AsyncMock(return_value=[])),
        patch("llc.services.portability.settle_imported_ceo", AsyncMock()),
        patch("llc.services.portability.index_after_commit", queue),
    ):
        return await PortabilityService(session or FakeAsyncSession()).execute_import({"agents": agents})


@pytest.mark.asyncio
async def test_an_import_queues_one_run_for_the_agents_that_landed() -> None:
    queue = MagicMock()
    await _import(queue, AsyncMock())
    (_session, agent_ids, company_id), _kwargs = queue.call_args
    assert queue.call_count == 1
    assert (agent_ids, str(company_id)) == (["new-one", "new-two"], _COMPANY)


@pytest.mark.asyncio
async def test_an_import_that_fails_later_rolls_the_queued_run_back_with_it(session, indexed) -> None:
    """The caller may still commit what it did itself; the agents of the import are gone."""
    queue, goals = MagicMock(wraps=index_after_commit), AsyncMock(side_effect=ValueError("bad goal"))
    with pytest.raises(TemplateImportError):
        await _import(queue, goals, session)
    assert (queue.call_count, goals.await_count) == (1, 1)  # it was queued, and then the goals failed
    await session.commit()
    await _finish_tasks()
    indexed.assert_not_called()


@pytest.mark.asyncio
async def test_a_hired_agent_is_queued_for_its_company() -> None:
    """Both ways to hire, with and without an approval, end in this function."""
    session, company = AsyncMock(add=MagicMock()), uuid.UUID(_COMPANY)
    hire = HirePayload(
        agent_id="new", agent_name="New", org_role="worker", adapter_config={}, model="m", instructions_file_path="i.md"
    )
    budget = MagicMock(provision_budget=AsyncMock())
    with (
        patch.object(agent_hire_service, "get_budget_service", return_value=budget),
        patch.object(agent_hire_service, "index_after_commit") as queue,
    ):
        await insert_hired_agent(session, company, hire)
    queue.assert_called_once_with(session, ["new"], company)


@pytest.mark.asyncio
async def test_a_saved_agent_is_queued_for_its_company() -> None:
    session, company = AsyncMock(), uuid.UUID(_COMPANY)
    node = SimpleNamespace(agent_id="a", company_id=company, reports_to=None, org_role="worker")
    service = AgentOrgService(session)
    with (
        patch.object(service, "get_node", AsyncMock(return_value=node)),
        patch("llc.services.capability_index.index_after_commit") as queue,
    ):
        await service.upsert_node("a", "A", capabilities="audits")
    queue.assert_called_once_with(session, ["a"], company)


@pytest.mark.asyncio
@pytest.mark.parametrize("company", [uuid.UUID(_COMPANY), None], ids=["in a company", "in none"])
async def test_a_changed_agent_is_queued_for_its_company(company) -> None:
    session = AsyncMock()
    node = SimpleNamespace(agent_id="a", company_id=company, reports_to=None, org_role="worker")
    service = AgentOrgService(session)
    with (
        patch.object(service, "get_node", AsyncMock(return_value=node)),
        patch("llc.services.capability_index.index_after_commit") as queue,
    ):
        await service.update_reporting_line("a", None, capabilities="audits")
    assert [call.args for call in queue.call_args_list] == ([(session, ["a"], company)] if company else [])
