# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Two admin screens' calls reach their registered routes and leave their record (#20904, #20905).

Each test reads the path out of the composable the screen calls, and sends it to the router as
``load_core_routers()`` registers it. A path that drifts on either side fails here. The panel specs
cover the other half: that the screen makes this call.
"""

from __future__ import annotations

import re
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import fastapi
from fastapi.testclient import TestClient

from api import admin_ownerless_chat_sessions as owner_route
from api import knowledge_chunked_upload as upload_route
from initialization.router_registry.core_routers import load_core_routers
from models.approval import Approval, ApprovalStatus
from services import chunked_upload as uploads
from services.approval_gate_service import ApprovalGateService
from services.audit.taxonomy import AuditAction

_COMPOSABLES = Path(__file__).resolve().parents[2] / "autobot-frontend" / "src" / "composables"


def _composable_call_path(composable: str, pattern: str) -> str:
    found = re.search(pattern, (_COMPOSABLES / composable).read_text(encoding="utf-8"))
    assert found, f"{composable} no longer makes the call this test follows"
    return found.group(1)


def _registered_client(router_name: str) -> TestClient:
    """An app holding one core router, mounted with the prefix the registry gives it."""
    router, prefix = next((entry[0], entry[1]) for entry in load_core_routers() if entry[3] == router_name)
    app = fastapi.FastAPI()
    app.include_router(router, prefix=f"/api{prefix}")
    return TestClient(app)


class _ApprovalQueueSession:
    """Holds the rows the real approval service adds; no pending proposal exists yet."""

    def __init__(self) -> None:
        self.rows: list = []
        self.commit = AsyncMock()
        self.refresh = AsyncMock()

    def add(self, row) -> None:
        self.rows.append(row)

    async def flush(self) -> None:
        for row in self.rows:
            row.id = row.id or uuid.uuid4()

    async def execute(self, query):
        found = MagicMock()
        found.scalars.return_value.first.return_value = None
        return found


def test_the_owner_screens_proposal_lands_in_the_approval_queue() -> None:
    path = _composable_call_path("useOwnerlessChatSessionsApi.ts", r"apiClient\.post\(\s*'([^']+)'")
    client, queue = _registered_client("admin_ownerless_chat_sessions"), _ApprovalQueueSession()
    client.app.dependency_overrides[owner_route.check_admin_permission] = lambda: True
    client.app.dependency_overrides[owner_route.get_current_user] = lambda: {"id": "admin-1"}
    client.app.dependency_overrides[owner_route.get_db_session] = lambda: queue
    manager = MagicMock(session_exists=AsyncMock(return_value=True), get_session_owner=AsyncMock(return_value=None))

    with (
        patch.object(owner_route, "get_chat_history_manager", return_value=manager),
        patch.object(owner_route, "active_user_id", AsyncMock(return_value="user-1")),
        patch.object(ApprovalGateService, "_notify", AsyncMock()),
    ):
        reply = client.post(path, json={"session_id": "s1", "owner": "alice"})

    assert reply.status_code == 201, reply.text
    [approval] = [row for row in queue.rows if isinstance(row, Approval)]
    assert approval.status == ApprovalStatus.PENDING.value
    assert approval.context["session_id"] == "s1" and approval.context["owner_id"] == "user-1"
    assert reply.json()["approval_id"] == str(approval.id)
    queue.commit.assert_awaited()


def test_the_upload_screens_free_call_writes_the_audit_record(tmp_path, monkeypatch) -> None:
    path = _composable_call_path("knowledge/useExpiredUploads.ts", r"apiClient\.delete\(\s*`([^`$]+)\$\{")
    monkeypatch.setenv("AUTOBOT_UPLOAD_STAGING_DIR", str(tmp_path))
    client = _registered_client("knowledge")
    client.app.dependency_overrides[upload_route.check_admin_permission] = lambda: True
    auth = MagicMock(get_user_from_request=lambda request: {"user_id": "admin-1"})
    written = AsyncMock()

    with (
        patch.object(upload_route, "get_auth_middleware", return_value=auth),
        patch("services.audit.store.insert_event", written),
        patch("services.audit.audit._after_commit", AsyncMock()),
    ):
        body = {"filename": "talk.mp4", "total_size": 10, "target": "transcript"}
        created = client.post(path.removesuffix("/expired/"), json=body)
        assert created.status_code == 200, created.text
        upload_id = created.json()["upload_id"]
        monkeypatch.setattr(uploads, "SESSION_TTL_S", -1)  # now past its time, so on the review list
        reply = client.delete(f"{path}{upload_id}")

    assert reply.status_code == 200, reply.text
    event = written.await_args.args[0]
    assert event.action == AuditAction.KNOWLEDGE_UPLOAD_SESSION_REMOVE.value
    assert event.resource_id == upload_id and event.actor_id == "admin-1"
    assert not (tmp_path / upload_id).exists()
