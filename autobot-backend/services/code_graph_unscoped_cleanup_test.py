# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Legacy unscoped code-graph rows: reported read-only, removed only by the approved handler (#21010, #17038)."""

import asyncio
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import api.knowledge_code_graph_cleanup as route
from api.user_management.dependencies import get_db_session
from auth_middleware import get_current_user
from models.approval import Approval
from services import approval_execution
from services import code_graph_unscoped_cleanup as svc
from services.approval_gate_service import ApprovalGateService
from testkit.canonical_gate import canonical_resolver
from testkit.fake_async_session import FakeAsyncSession
from testkit.fake_graph_collection import OTHER_SOURCE, SOURCE, FakeGraphCollection, legacy_records, sample_records

_ADMIN = {"username": "admin", "role": "admin", "user_id": "admin-1"}
_URL = "/api/code-graph-unscoped"


class _Deletable(FakeGraphCollection):
    """The read-only fake plus ``delete`` and paged ``get``, as the cleanup needs."""

    def __init__(self, records):
        super().__init__(records)
        self.deleted: list[str] = []

    def get(self, ids=None, where=None, include=None, limit=None, offset=0):
        found = super().get(ids=ids, where=where, include=include)
        end = None if limit is None else offset + limit
        return {"ids": found["ids"][offset:end], "metadatas": found["metadatas"][offset:end]}

    def delete(self, ids):
        self.deleted += list(ids)
        self._records = [r for r in self._records if r[0] not in ids]


def _graph(records):
    collection = _Deletable(records)
    return collection, patch.object(svc, "_open_collection", return_value=collection)


def test_the_scan_names_only_rows_with_no_source_and_deletes_nothing():
    legacy = legacy_records()
    collection, patched = _graph(sample_records(source_id=SOURCE) + sample_records(source_id=OTHER_SOURCE) + legacy)
    with patched:
        report = asyncio.run(svc.scan_unscoped_records())
    assert report.available and sorted(report.ids) == sorted(i for i, _ in legacy)
    assert collection.deleted == []


def test_a_legacy_edge_whose_source_id_is_its_caller_is_still_unscoped():
    """Before #21010 ``source_id`` on an edge held the caller node id: that is not a registry source."""
    collection, patched = _graph(legacy_records())
    with patched:
        assert "edge::pkg.b.caller::target" in asyncio.run(svc.scan_unscoped_records()).ids


def test_an_unreadable_graph_is_unavailable_not_clean():
    with patch.object(svc, "_open_collection", return_value=None):
        report = asyncio.run(svc.scan_unscoped_records())
    assert report.available is False and report.ids == []


def test_the_scan_pages_through_a_graph_larger_than_one_page(monkeypatch):
    monkeypatch.setattr(svc, "PAGE_SIZE", 4)
    collection, patched = _graph(sample_records() + legacy_records())
    with patched:
        assert len(asyncio.run(svc.scan_unscoped_records()).ids) == 3


def test_the_approved_delete_removes_only_the_rows_still_unscoped():
    scoped = sample_records(source_id=SOURCE)
    collection, patched = _graph(scoped + legacy_records())
    with patched:
        deleted, reason = asyncio.run(svc.delete_unscoped_records())
    assert (deleted, reason) == (3, None)
    assert sorted(collection.deleted) == sorted(i for i, _ in legacy_records())
    assert [i for i, _ in collection._records] == [i for i, _ in scoped], "scoped rows were touched"


def test_a_delete_with_nothing_unscoped_reports_that_and_deletes_nothing():
    collection, patched = _graph(sample_records())
    with patched:
        deleted, reason = asyncio.run(svc.delete_unscoped_records())
    assert deleted == 0 and "no unscoped rows" in reason and collection.deleted == []


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(route.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: _ADMIN
    app.dependency_overrides[get_db_session] = lambda: FakeAsyncSession(assign_ids=uuid.uuid4)
    return TestClient(app)


def _as_admin():
    auth = MagicMock()
    auth.get_user_from_request.return_value = _ADMIN
    return canonical_resolver("auth_rbac.resolve_human_user", auth)


def test_the_report_route_counts_without_deleting():
    collection, patched = _graph(sample_records() + legacy_records())
    with patched, _as_admin():
        response = _client().get(_URL)
    assert response.status_code == 200, response.text
    assert response.json() == {"available": True, "unscoped": 3} and collection.deleted == []


def test_a_proposal_with_nothing_to_remove_is_refused():
    collection, patched = _graph(sample_records())
    with patched, _as_admin():
        response = _client().post(f"{_URL}/cleanup-requests")
    assert response.status_code == 409 and collection.deleted == []


def test_a_proposal_for_an_unreadable_graph_is_refused():
    with patch.object(svc, "_open_collection", return_value=None), _as_admin():
        assert _client().post(f"{_URL}/cleanup-requests").status_code == 503


def test_the_action_is_registered_server_only_and_admin_decided():
    from services import approval_execution

    svc.register_unscoped_delete()
    assert svc.ACTION in approval_execution._REGISTRY
    assert svc.ACTION in approval_execution._SERVER_ONLY and svc.ACTION in approval_execution._ADMIN_ONLY


def _approval(collection):
    return MagicMock(id=uuid.uuid4(), context={"action": svc.ACTION, "collection": collection})


def test_an_approval_naming_another_collection_deletes_nothing():
    collection, patched = _graph(sample_records() + legacy_records())
    record = AsyncMock()
    with patched, patch.object(svc, "record_cleanup_outcome", record), pytest.raises(approval_execution.ActionRefused):
        asyncio.run(svc.execute_unscoped_delete(_approval("other_subsystem_vectors"), MagicMock()))
    assert collection.deleted == [] and len(collection._records) == len(sample_records() + legacy_records())
    kwargs = record.await_args.kwargs
    assert kwargs["done"] is False and kwargs["reason"] == "wrong collection"


def test_an_approval_naming_the_graph_deletes_only_the_still_unscoped_rows():
    scoped = sample_records(source_id=SOURCE)
    collection, patched = _graph(scoped + legacy_records())
    record = AsyncMock()
    with (
        patched,
        patch.object(svc, "collection_name", return_value="graph"),
        patch.object(svc, "record_cleanup_outcome", record),
    ):
        asyncio.run(svc.execute_unscoped_delete(_approval("graph"), MagicMock()))
    assert sorted(collection.deleted) == sorted(i for i, _ in legacy_records())
    assert [i for i, _ in collection._records] == [i for i, _ in scoped], "scoped rows were touched"
    record.assert_awaited_once()
    kwargs = record.await_args.kwargs
    assert kwargs["done"] is True and kwargs["operation"] == "code_graph.unscoped_delete"
    assert kwargs["resource"] == "chroma:graph"


def test_an_unreadable_graph_fails_the_action_after_recording_it():
    record = AsyncMock()
    with (
        patch.object(svc, "collection_name", return_value="graph"),
        patch.object(svc, "delete_unscoped_records", AsyncMock(return_value=(0, "the code graph could not be read"))),
        patch.object(svc, "record_cleanup_outcome", record),
        pytest.raises(RuntimeError, match="could not be read"),
    ):
        asyncio.run(svc.execute_unscoped_delete(_approval("graph"), MagicMock()))
    assert record.await_args.kwargs["done"] is False


def test_a_partial_delete_keeps_its_partial_trail_and_fails_the_action():
    record = AsyncMock()
    with (
        patch.object(svc, "collection_name", return_value="graph"),
        patch.object(svc, "delete_unscoped_records", AsyncMock(return_value=(2, "the delete did not complete"))),
        patch.object(svc, "record_cleanup_outcome", record),
        pytest.raises(RuntimeError),
    ):
        asyncio.run(svc.execute_unscoped_delete(_approval("graph"), MagicMock()))
    assert record.await_args.kwargs["partial"] is True and record.await_args.kwargs["done"] is False


def test_an_empty_graph_is_a_recorded_no_op_that_does_not_raise():
    record = AsyncMock()
    with (
        patch.object(svc, "collection_name", return_value="graph"),
        patch.object(svc, "delete_unscoped_records", AsyncMock(return_value=(0, svc.NOTHING_UNSCOPED))),
        patch.object(svc, "record_cleanup_outcome", record),
    ):
        asyncio.run(svc.execute_unscoped_delete(_approval("graph"), MagicMock()))
    assert record.await_args.kwargs["done"] is True


async def _noop():
    return None


@pytest.fixture
def chain(monkeypatch):
    monkeypatch.setattr(approval_execution, "_REGISTRY", {})
    monkeypatch.setattr(approval_execution, "_PROPOSERS", {})
    monkeypatch.setattr(ApprovalGateService, "_notify", lambda self, event, approval: _noop())
    audit = AsyncMock(return_value=True)
    monkeypatch.setattr(approval_execution, "audit_log", audit)
    monkeypatch.setattr("services.kb_cleanup_proposals.audit_log", audit)
    svc.register_unscoped_delete()


def test_a_proposal_is_created_pending_and_deletes_nothing(chain):
    session = FakeAsyncSession(assign_ids=uuid.uuid4)
    collection, patched = _graph(sample_records() + legacy_records())
    app = FastAPI()
    app.include_router(route.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: _ADMIN
    app.dependency_overrides[get_db_session] = lambda: session
    with patched, _as_admin():
        response = TestClient(app).post(f"{_URL}/cleanup-requests")
    assert response.status_code == 201, response.text
    assert response.json()["unscoped"] == 3 and response.json()["status"] == "pending"
    approval = next(o for o in session.added if isinstance(o, Approval))
    assert approval.status == "pending" and approval.context["action"] == svc.ACTION
    assert collection.deleted == []
