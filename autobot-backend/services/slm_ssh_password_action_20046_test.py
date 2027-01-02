# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#20046: a node's stored SSH password is deleted only by an approved proposal, with an audit record."""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from api import internal_slm_credential_proposals as proposals
from autobot_shared.http_egress_guard import EGRESS_POLICY
from autobot_shared.slm_credential_actions import PROPOSAL_PATH, SSH_PASSWORD_DELETE
from models.approval import ApprovalStatus
from services import approval_execution
from services import slm_ssh_password_action as action
from services.approval_gate_service import ApprovalGateService
from services.audit.taxonomy import AuditAction
from testkit.fake_async_session import FakeAsyncSession, FakeResult

ACTION = SSH_PASSWORD_DELETE.name

_KEY = "k" * 40  # pragma: allowlist secret
_DECIDER = uuid.UUID(
    "00000000-0000-4000-8000-000000000006"
)  # fixed: a random id gives each xdist worker a different test id
_APPROVAL_ID = uuid.UUID("00000000-0000-4000-8000-000000000007")
_CREATED_ID = uuid.UUID("00000000-0000-4000-8000-000000000008")
_PENDING_ID = uuid.UUID("00000000-0000-4000-8000-000000000009")


def _approval(decider: uuid.UUID | None = _DECIDER, node_id: str = "node-a") -> SimpleNamespace:
    approval = SimpleNamespace(
        id=_APPROVAL_ID,
        decided_by_user="owner",
        status=ApprovalStatus.APPROVED.value,
        context={"action": ACTION, "node_id": node_id, "credential_kind": "ssh_password"},
    )
    approval_execution.set_verified_decider(approval, decider)
    return approval


def _session() -> FakeAsyncSession:
    return FakeAsyncSession()


def test_the_audit_name_is_a_taxonomy_member() -> None:
    assert action._AUDIT_ACTION in {member.value for member in AuditAction}


@pytest.mark.parametrize(("removed", "said"), [(True, "deleted"), (False, "no stored"), (None, "no longer exists")])
async def test_approval_deletes_and_audits(removed: bool | None, said: str) -> None:
    session = _session()
    with (
        patch.object(action, "_delete_in_slm", AsyncMock(return_value=removed)) as delete,
        patch.object(action, "audit_log", AsyncMock()) as audit,
    ):
        await action.execute_ssh_password_delete(_approval(), session)
    delete.assert_awaited_once_with("node-a", ANY)
    assert said in session.added[-1].body
    kwargs = audit.await_args.kwargs
    assert kwargs["result"] == "success" and kwargs["resource"] == "node:node-a"
    assert kwargs["details"]["credential_kind"] == "ssh_password" and "password" not in str(kwargs["details"]).replace(
        "ssh_password", ""
    )


async def test_a_failed_deletion_is_audited_failed_and_raised() -> None:
    with (
        patch.object(action, "_delete_in_slm", AsyncMock(side_effect=RuntimeError("down"))),
        patch.object(action, "audit_log", AsyncMock()) as audit,
        pytest.raises(RuntimeError),
    ):
        await action.execute_ssh_password_delete(_approval(), _session())
    assert audit.await_args.kwargs["result"] == "failed"


async def test_no_verified_decider_deletes_nothing() -> None:
    with (
        patch.object(action, "_delete_in_slm", AsyncMock()) as delete,
        patch.object(action, "audit_log", AsyncMock()) as audit,
        pytest.raises(ValueError),
    ):
        await action.execute_ssh_password_delete(_approval(decider=None), _session())
    delete.assert_not_awaited()
    assert audit.await_args.kwargs["result"] == "denied"


async def _decide(method: str) -> AsyncMock:
    """Run approve or reject through the real gate service; returns the SLM deletion mock."""
    action.register_ssh_password_action()
    approval = _approval()
    # the gate's _get_or_raise awaits session.execute: the shared fake answers it with the approval
    service = ApprovalGateService(FakeAsyncSession(results=[FakeResult([approval])]))
    with (
        patch.object(ApprovalGateService, "_transition", AsyncMock(return_value=approval)),
        patch.object(action, "_delete_in_slm", AsyncMock(return_value=True)) as delete,
        patch.object(action, "audit_log", AsyncMock()),
    ):
        kwargs = {"decider_id": _DECIDER} if method == "approve" else {}
        await getattr(service, method)(approval.id, "owner", author_type="user", **kwargs)
    return delete


async def test_approving_deletes_and_rejecting_keeps_it() -> None:
    (await _decide("approve")).assert_awaited_once_with("node-a", ANY)
    (await _decide("reject")).assert_not_awaited()


def test_the_action_is_server_only_with_the_proposer_named() -> None:
    action.register_ssh_password_action()
    assert approval_execution.is_server_only_action(ACTION)
    assert approval_execution.registered_action_proposers()[ACTION] == action.PROPOSED_BY


# --- the proposal route -------------------------------------------------


def _client(existing: list, created: SimpleNamespace | None = None):
    app = FastAPI()
    app.include_router(proposals.router, prefix="/api")
    app.dependency_overrides[proposals.get_db_session] = lambda: FakeAsyncSession()
    service = MagicMock()
    service.list_approvals = AsyncMock(return_value=existing)
    service.create_approval = AsyncMock(return_value=created or SimpleNamespace(id=_CREATED_ID, status="pending"))
    return TestClient(app), service


def _post(client: TestClient, service: MagicMock, headers: dict | None = None, node_id: str = "node-a"):
    with patch.object(proposals, "ApprovalGateService", return_value=service):
        return client.post(PROPOSAL_PATH, json={"action": ACTION, "node_id": node_id}, headers=headers or {})


def test_the_route_refuses_without_the_key(monkeypatch) -> None:
    monkeypatch.setenv("AUTOBOT_INTERNAL_API_KEY", _KEY)
    client, service = _client([])
    assert _post(client, service).status_code == 403
    assert _post(client, service, {"X-Internal-API-Key": "wrong"}).status_code == 403
    service.create_approval.assert_not_awaited()


def test_a_proposal_names_the_node_and_kind_and_never_a_value(monkeypatch) -> None:
    monkeypatch.setenv("AUTOBOT_INTERNAL_API_KEY", _KEY)
    client, service = _client([])
    response = _post(client, service, {"X-Internal-API-Key": _KEY})
    assert response.status_code == 201 and response.json()["created"] is True
    kwargs = service.create_approval.await_args.kwargs
    assert kwargs["context"] == {"action": ACTION, "node_id": "node-a", "credential_kind": "ssh_password"}
    assert "node-a" in kwargs["title"] and kwargs["requested_by_agent"] == "slm-enrollment:node-a"


def test_a_retried_enrollment_does_not_duplicate_the_pending_proposal(monkeypatch) -> None:
    monkeypatch.setenv("AUTOBOT_INTERNAL_API_KEY", _KEY)
    pending = SimpleNamespace(id=_PENDING_ID, status="pending")
    client, service = _client([pending])
    response = _post(client, service, {"X-Internal-API-Key": _KEY})
    assert response.status_code == 201 and response.json() == {
        "approval_id": str(pending.id),
        "status": "pending",
        "created": False,
    }
    service.create_approval.assert_not_awaited()


def test_a_node_id_cannot_smuggle_a_value(monkeypatch) -> None:
    monkeypatch.setenv("AUTOBOT_INTERNAL_API_KEY", _KEY)
    client, service = _client([])
    assert _post(client, service, {"X-Internal-API-Key": _KEY}, node_id="a b/../c").status_code == 422


async def test_require_internal_key_raises_403() -> None:
    with pytest.raises(HTTPException) as err:
        await proposals.require_internal_api_key(None)
    assert err.value.status_code == 403


async def test_no_committed_entry_means_nothing_is_deleted() -> None:
    """#17038: the paper trail comes first, durably."""
    delete = AsyncMock(return_value=True)
    with (
        patch.object(action, "_delete_in_slm", delete),
        patch.object(action, "audit_log", AsyncMock(return_value=False)) as audit,
        pytest.raises(ValueError),
    ):
        await action.execute_ssh_password_delete(_approval(), _session())
    delete.assert_not_awaited()
    assert audit.await_args.kwargs["durable"] is True
    assert audit.await_args.kwargs["details"]["phase"] == "intent"


def test_the_backend_calls_the_slm_directly_never_through_the_edge() -> None:
    url = action.slm_direct_url()
    assert url.startswith("http://") and "/slm" not in url and "/api/internal" not in url


def test_the_direct_url_follows_the_ssot_tls_setting() -> None:
    from autobot_shared.ssot_config import config  # noqa: PLC0415

    with patch.object(config.tls, "slm_tls_enabled", True):
        assert action.slm_direct_url().startswith("https://")


class _Resp:
    def __init__(self, status: int, body):
        self.status, self._body = status, body

    async def json(self, content_type=None):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


def _slm_answers(monkeypatch, response: _Resp) -> None:
    monkeypatch.setenv("AUTOBOT_INTERNAL_API_KEY", _KEY)

    @asynccontextmanager
    async def tracked_request(method, url, **kwargs):
        yield response

    monkeypatch.setattr(action, "get_http_client", lambda: MagicMock(tracked_request=tracked_request))


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (_Resp(404, {"detail": "Node not found"}), None),
        (_Resp(200, {"deleted": True}), True),
        (_Resp(200, {"deleted": False}), False),
    ],
)
async def test_only_the_slms_own_node_not_found_reads_as_a_missing_node(monkeypatch, response, expected) -> None:
    _slm_answers(monkeypatch, response)
    assert await action._delete_in_slm("node-a", "approval") is expected


@pytest.mark.parametrize(
    "response", [_Resp(404, {"detail": "Not Found"}), _Resp(404, ValueError("html")), _Resp(404, [1])]
)
async def test_a_misrouted_404_is_a_failure_not_a_missing_node(monkeypatch, response) -> None:
    _slm_answers(monkeypatch, response)
    with pytest.raises(RuntimeError, match="wrong place"):
        await action._delete_in_slm("node-a", "approval")


# --- the request itself, on the pooled client (#12979) ----------------------


def _pooled(status: int, body: dict) -> tuple[MagicMock, list]:
    """A stand-in for the pooled client: records each tracked request and answers it."""
    calls: list = []
    response = MagicMock(status=status, json=AsyncMock(return_value=body))

    @asynccontextmanager
    async def tracked_request(method, url, **kwargs):
        calls.append((method, url, kwargs))
        yield response

    return MagicMock(tracked_request=tracked_request), calls


async def test_the_slm_call_carries_the_key_timeout_and_policy_on_this_request_only(monkeypatch) -> None:
    monkeypatch.setenv("AUTOBOT_INTERNAL_API_KEY", "k" * 32)
    client, calls = _pooled(200, {"deleted": True})
    with patch.object(action, "get_http_client", return_value=client):
        assert await action._delete_in_slm("node-a", "approval-1") is True
    ((method, url, kwargs),) = calls
    assert method == "DELETE" and url.startswith(action.slm_direct_url()) and "node-a" in url
    assert kwargs["headers"] == action.node_proxy.internal_headers() and "k" * 32 in kwargs["headers"].values()
    assert kwargs["params"] == {action.APPROVAL_QUERY: "approval-1"}
    assert kwargs["timeout"].total >= action.node_proxy.node_timeout()
    assert kwargs["allow_redirects"] is False and kwargs["guard_egress"] is EGRESS_POLICY


async def test_a_refusing_slm_is_raised(monkeypatch) -> None:
    monkeypatch.setenv("AUTOBOT_INTERNAL_API_KEY", "k" * 32)
    client, _ = _pooled(500, {})
    with patch.object(action, "get_http_client", return_value=client), pytest.raises(RuntimeError, match="HTTP 500"):
        await action._delete_in_slm("node-a", "approval-1")
