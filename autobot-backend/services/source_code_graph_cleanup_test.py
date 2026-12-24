# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A deleted source's orphaned code graph: the proposal is filed once, the approved action removes only that graph."""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles

from models.approval import Approval, ApprovalComment, TaskApprovalLink
from services import source_code_graph_cleanup_action as action
from services import source_code_graph_cleanup_proposals as proposals
from services.approval_gate_service import ApprovalGateService
from services.audit.taxonomy import AuditAction


@compiles(JSONB, "sqlite")
def _jsonb_as_json(element, compiler, **kw):
    return "JSON"


@pytest.fixture
async def factory(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")  # canonical: ignore py-adhoc-db-engine
    async with engine.begin() as conn:
        for model in (Approval, ApprovalComment, TaskApprovalLink):
            await conn.run_sync(model.__table__.create)
    sessions = async_sessionmaker(engine, expire_on_commit=False)  # canonical: ignore py-adhoc-db-engine
    monkeypatch.setattr("user_management.database.get_async_session_factory", lambda: sessions)
    monkeypatch.setattr(ApprovalGateService, "_notify", AsyncMock())
    yield sessions
    await engine.dispose()


async def test_a_proposal_is_created_once_with_the_source_in_its_context(factory) -> None:
    first = await proposals.propose_graph_removal("s", "name")
    again = await proposals.propose_graph_removal("s", "name")

    assert first and again is None
    async with factory() as db:
        (row,) = (await db.execute(select(Approval))).scalars().all()
    assert row.requested_by_agent == proposals.REQUESTED_BY
    assert row.context == {"action": action.ACTION, "source_id": "s", "source_name": "name"}
    assert row.status == "pending"


class _Graph:
    """A sync two-source collection with ChromaDB's get(where=) and delete(ids=)."""

    def __init__(self) -> None:
        self.owner = {f"{sid}:n{i}": sid for sid in ("src-a", "src-b") for i in range(3)}
        self.fail_delete = False

    def get(self, where=None, include=None, limit=None, offset=0) -> dict:
        ids = [rid for rid, sid in self.owner.items() if sid == where["source_id"]["$eq"]]
        ids = ids[offset : offset + limit] if limit else ids[offset:]
        return {"ids": ids, "metadatas": [{"record_type": "node", "source_id": self.owner[rid]} for rid in ids]}

    def delete(self, ids) -> None:
        if self.fail_delete:
            raise RuntimeError("store down")
        for rid in ids:
            self.owner.pop(rid, None)


@pytest.fixture
def graph(monkeypatch):
    store = _Graph()
    monkeypatch.setattr("api.codebase_analytics.storage.require_code_graph_collection", AsyncMock(return_value=store))
    return store


@pytest.fixture(autouse=True)
def source_gone(monkeypatch):
    """By default the proposal's source is absent from the registry, as it is after a successful delete."""
    lookup = AsyncMock(return_value=None)
    monkeypatch.setattr("api.codebase_analytics.source_storage.get_source", lookup)
    return lookup


@pytest.fixture
def audit(monkeypatch):
    sink = AsyncMock(return_value=True)
    monkeypatch.setattr("services.kb_cleanup_proposals.audit_log", sink)
    return sink


def _approval(source_id: str = "src-a"):
    context = {"action": action.ACTION, "source_id": source_id}
    return SimpleNamespace(id=uuid.uuid4(), context=context, decided_by_user="admin")


async def test_the_approved_action_removes_only_the_named_sources_graph(graph, audit) -> None:
    session = MagicMock(commit=AsyncMock())

    await action.execute_source_code_graph_cleanup(_approval("src-a"), session)

    assert set(graph.owner.values()) == {"src-b"}
    assert audit.await_args.args[0] == AuditAction.CODE_SOURCE_GRAPH_CLEANUP.value
    assert audit.await_args.kwargs["result"] == "success"


async def test_a_failed_delete_is_recorded_as_failed_and_raised(graph, audit) -> None:
    graph.fail_delete = True
    session = MagicMock(commit=AsyncMock())

    with pytest.raises(RuntimeError, match="did not complete"):
        await action.execute_source_code_graph_cleanup(_approval("src-a"), session)

    assert len(graph.owner) == 6
    assert audit.await_args.kwargs["result"] == "failed"
    assert "did NOT run" in session.add.call_args.args[0].body


async def test_a_source_that_is_still_registered_keeps_its_graph(graph, audit, source_gone) -> None:
    source_gone.return_value = SimpleNamespace(id="src-a")
    session = MagicMock(commit=AsyncMock())

    with pytest.raises(RuntimeError, match="did not complete"):
        await action.execute_source_code_graph_cleanup(_approval("src-a"), session)

    assert len(graph.owner) == 6
    assert audit.await_args.kwargs["result"] == "failed"


async def test_a_failed_registry_lookup_fails_closed(graph, audit, source_gone) -> None:
    source_gone.side_effect = RuntimeError("redis down")
    session = MagicMock(commit=AsyncMock())

    with pytest.raises(RuntimeError, match="did not complete"):
        await action.execute_source_code_graph_cleanup(_approval("src-a"), session)

    assert len(graph.owner) == 6


async def test_a_delete_that_stops_part_way_is_recorded_as_partial(graph, audit, monkeypatch) -> None:
    monkeypatch.setattr("services.knowledge.code_graph_prune.DELETE_BATCH_SIZE", 1)
    real_delete, calls = graph.delete, []

    def second_batch_fails(ids) -> None:
        calls.append(ids)
        if len(calls) > 1:
            raise RuntimeError("store down")
        real_delete(ids)

    graph.delete = second_batch_fails
    session = MagicMock(commit=AsyncMock())

    with pytest.raises(RuntimeError, match="did not complete"):
        await action.execute_source_code_graph_cleanup(_approval("src-a"), session)

    body = session.add.call_args.args[0].body
    assert "PARTIALLY done" in body and "(1 record(s))" in body
    assert audit.await_args.kwargs["result"] == "failed"
