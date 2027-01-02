# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The SLM's internal propose and claim routes, through the REAL auth gate (#20046, #16333).

The route modules' own tests call the handlers directly and miss the gate: ``get_current_user`` refuses
the internal key on any route that does not name its caller with ``service_opt_in``. Here the REAL
``auth_middleware`` resolves the key; only the database, the approval service and the audit store are
stood in for.
"""

import importlib
import sys
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import auth_service_opt_in
from autobot_shared import node_proxy
from autobot_shared.slm_credential_actions import (
    KEYED_ACTIONS,
    PROPOSAL_PATH,
    SLM_SECRET_MIGRATE,
    SLM_SECRET_REMOTE_COPY_REMOVE,
    SLM_SSO_CONFIG_RESEAL,
    SSH_PASSWORD_DELETE,
    batch_id,
    claim_path,
    sso_reseal_subject,
)
from testkit.fake_async_session import FakeAsyncSession

KEY = "k" * 40  # pragma: allowlist secret
KEY_HEADERS = {"X-Internal-API-Key": KEY}
NODE = {"action": SSH_PASSWORD_DELETE.name, "node_id": "node-a"}
CLAIM = claim_path(str(uuid.UUID(int=1)))  # fixed: a random id gives each xdist worker a different test id
PROPOSE = PROPOSAL_PATH


@pytest.fixture
def world(real_auth_middleware, monkeypatch):
    """The router imported against the real auth module, with the real key check and a recorded audit."""
    monkeypatch.setitem(sys.modules, "auth_middleware", real_auth_middleware)
    monkeypatch.delitem(sys.modules, "api.internal_slm_credential_proposals", raising=False)
    module = importlib.import_module("api.internal_slm_credential_proposals")
    monkeypatch.setattr(node_proxy, "internal_api_key", lambda: KEY)
    monkeypatch.setattr(real_auth_middleware, "resolve_human_user", AsyncMock(return_value=None))
    approval = SimpleNamespace(id=uuid.UUID("00000000-0000-4000-8000-00000000000c"), status="pending")
    service = MagicMock()
    service.list_approvals = AsyncMock(return_value=[])
    service.create_approval = AsyncMock(return_value=approval)
    claim = AsyncMock()
    monkeypatch.setattr(module, "ApprovalGateService", lambda _session: service)
    monkeypatch.setattr(module, "claim_approval", claim)
    app = FastAPI()
    app.include_router(module.router, prefix="/api")
    app.dependency_overrides[module.get_db_session] = lambda: FakeAsyncSession()
    with patch("services.audit.audit.record_committed", AsyncMock(return_value=True)) as recorded:
        yield SimpleNamespace(
            client=TestClient(app, raise_server_exceptions=False), service=service, claim=claim, audit=recorded
        )
    sys.modules.pop("api.internal_slm_credential_proposals", None)


def test_the_slm_key_proposes_through_the_real_gate_and_the_admission_is_audited(world) -> None:
    response = world.client.post(PROPOSE, json=NODE, headers=KEY_HEADERS)
    assert response.status_code == 201 and response.json()["created"] is True
    event = world.audit.await_args.args[0]
    assert event.actor_id == "service:slm-credential-actions" and event.resource_id == PROPOSE


def test_the_slm_key_claims_through_the_real_gate(world) -> None:
    response = world.client.post(
        CLAIM, json={"action": SSH_PASSWORD_DELETE.name, "node_id": "node-a"}, headers=KEY_HEADERS
    )
    assert response.status_code == 200 and response.json()["node_id"] == "node-a"
    world.claim.assert_awaited_once()


@pytest.mark.parametrize("url", [PROPOSE, CLAIM], ids=["propose", "claim"])
@pytest.mark.parametrize("headers", [{}, {"X-Internal-API-Key": "wrong"}], ids=["no_key", "wrong_key"])
def test_no_key_or_a_wrong_key_is_refused_and_nothing_is_proposed_or_spent(world, url, headers) -> None:
    body = NODE
    assert world.client.post(url, json=body, headers=headers).status_code in (401, 403)
    world.service.create_approval.assert_not_awaited()
    world.claim.assert_not_awaited()


def test_the_admission_is_recorded_before_the_route_runs(world) -> None:
    world.audit.return_value = False  # fail closed: an unrecorded admission is refused
    assert world.client.post(PROPOSE, json=NODE, headers=KEY_HEADERS).status_code == 503
    world.service.create_approval.assert_not_awaited()


def test_all_handlers_name_the_one_caller() -> None:
    module = importlib.import_module("api.internal_slm_credential_proposals")
    for handler in (
        module.propose_credential_change,
        module.claim_credential_approval,
        module.report_credential_outcome,
    ):
        assert getattr(handler, auth_service_opt_in.SERVICE_OPT_IN_ATTR) == module.SLM_CALLER


@pytest.mark.parametrize("node_id", [".", ".."], ids=["dot", "dotdot"])
def test_a_dot_segment_node_id_is_refused_before_it_can_vanish_from_the_delete_path(world, node_id) -> None:
    response = world.client.post(PROPOSE, json={**NODE, "node_id": node_id}, headers=KEY_HEADERS)
    assert response.status_code == 422
    world.service.create_approval.assert_not_awaited()


def test_propose_is_refused_with_a_clear_message_when_slm_and_backend_are_split(world) -> None:
    from autobot_shared.slm_credential_actions import SPLIT_DEPLOYMENT_MESSAGE  # noqa: PLC0415
    from autobot_shared.ssot_config import config  # noqa: PLC0415

    with patch.object(config.vm, "slm", "slm.cluster.example"), patch.object(config.tls, "slm_tls_enabled", False):
        response = world.client.post(PROPOSE, json=NODE, headers=KEY_HEADERS)
    assert response.status_code == 409 and response.json()["detail"] == SPLIT_DEPLOYMENT_MESSAGE
    world.service.create_approval.assert_not_awaited()


_KEYS = ["hf_token", "sso:provider:0b9c1c1e-0000-4000-8000-000000000001:client_secret"]  # pragma: allowlist secret
_MIGRATION = {"action": SLM_SECRET_MIGRATE.name, "node_id": batch_id(_KEYS), "keys": _KEYS}


def test_the_slm_proposes_moving_n_secrets_in_one_approval_naming_keys_and_never_a_value(world) -> None:
    """#22630: one approval covers N key NAMES (an SSO key too), carried in ``keys``, not in ``node_id``."""
    response = world.client.post(PROPOSE, json=_MIGRATION, headers=KEY_HEADERS)

    assert response.status_code == 201 and response.json()["created"] is True
    created = world.service.create_approval.await_args.kwargs
    assert created["context"] == {
        "action": SLM_SECRET_MIGRATE.name,
        "node_id": batch_id(_KEYS),
        "credential_kind": "slm_system_secret",
        "keys": sorted(_KEYS),
    }
    assert "2 SLM secret(s)" in created["title"] and "hf_token" in created["description"]
    assert created["requested_by_agent"] == f"slm-vault:{batch_id(_KEYS)}"


@pytest.mark.parametrize(
    "body",
    [
        {"action": SLM_SECRET_MIGRATE.name, "node_id": "hf_token"},
        {**_MIGRATION, "node_id": batch_id(["other"])},
        {**_MIGRATION, "keys": ["has space"]},
        {"action": SSH_PASSWORD_DELETE.name, "node_id": "node-a", "keys": ["hf_token"]},
    ],
    ids=["no-keys", "digest-mismatch", "bad-key-name", "keys-on-another-action"],
)
def test_a_migration_proposal_must_name_its_keys_and_match_their_digest(world, body) -> None:
    assert world.client.post(PROPOSE, json=body, headers=KEY_HEADERS).status_code == 422
    world.service.create_approval.assert_not_awaited()


def test_the_real_gate_admits_the_slm_key_to_the_migration_claim_route_and_hands_the_claim_to_the_stubbed_service(
    world,
) -> None:
    response = world.client.post(CLAIM, json=_MIGRATION, headers=KEY_HEADERS)
    assert response.status_code == 200 and response.json()["node_id"] == batch_id(_KEYS)
    world.claim.assert_awaited_once()


def test_a_claim_for_another_key_set_is_refused_before_the_gate(world) -> None:
    other = {**_MIGRATION, "keys": [*_KEYS, "extra_key"]}
    assert world.client.post(CLAIM, json=other, headers=KEY_HEADERS).status_code == 422
    world.claim.assert_not_awaited()


_REMOTE_COPY = {"action": SLM_SECRET_REMOTE_COPY_REMOVE.name, "node_id": batch_id(["hf_token"]), "keys": ["hf_token"]}


def test_the_slm_files_a_remote_copy_removal_proposal_naming_the_deleted_key(world) -> None:
    """#23199 option B: the deleted key's NAME travels in ``keys``; the approval asks a human, it deletes nothing."""
    response = world.client.post(PROPOSE, json=_REMOTE_COPY, headers=KEY_HEADERS)

    assert response.status_code == 201 and response.json()["created"] is True
    created = world.service.create_approval.await_args.kwargs
    assert created["context"] == {
        "action": SLM_SECRET_REMOTE_COPY_REMOVE.name,
        "node_id": batch_id(["hf_token"]),
        "credential_kind": "slm_secret_remote_copy",
        "keys": ["hf_token"],
    }
    assert "hf_token" in created["description"] and "nothing is deleted" in created["description"]


def test_a_remote_copy_removal_proposal_without_its_keys_is_refused(world) -> None:
    body = {"action": SLM_SECRET_REMOTE_COPY_REMOVE.name, "node_id": batch_id(["hf_token"])}
    assert world.client.post(PROPOSE, json=body, headers=KEY_HEADERS).status_code == 422
    world.service.create_approval.assert_not_awaited()


def test_the_route_files_keys_for_exactly_the_shared_keyed_actions(world) -> None:
    """The route's action objects and the schema's names are one set (#23199)."""
    route = sys.modules["api.internal_slm_credential_proposals"]  # imported by the fixture
    assert {action.name for action in route.KEYED} == KEYED_ACTIONS


@pytest.mark.parametrize(
    ("node_id", "expected"),
    [(sso_reseal_subject("0123456789abcdef"), 201), ("sso-providers", 422), ("node-a", 422)],
    ids=["bound-to-a-key", "no-key", "another-subject"],
)
def test_a_reseal_proposal_must_name_the_sso_provider_subject(world, node_id, expected) -> None:
    body = {"action": SLM_SSO_CONFIG_RESEAL.name, "node_id": node_id}
    assert world.client.post(PROPOSE, json=body, headers=KEY_HEADERS).status_code == expected
    assert world.service.create_approval.await_count == (1 if expected == 201 else 0)
