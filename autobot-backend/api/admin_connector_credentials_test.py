# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Clear-text connector credentials: read-only scan, admin-only route, rewrite only after approval (#20701).

#22629: copying legacy credentials into the vault is likewise only PROPOSED here and runs only after approval.
"""

import json
import uuid
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import api.admin_connector_credentials as route
from api.user_management.dependencies import get_db_session
from auth_middleware import get_current_user
from models.approval import Approval, ApprovalComment
from services import approval_execution
from services import connector_credential_cleanup_action as action
from services import connector_credential_scan as scan
from services import connector_vault_import_action as vault_import
from services.approval_gate_service import ApprovalGateService
from testkit.approval_chain import ApprovalChain, approval_chain  # noqa: F401 -- fixture
from testkit.canonical_gate import canonical_resolver, real_admin_gate
from testkit.fake_approval_session import ApprovalClaimSession
from testkit.fake_async_session import FakeAsyncSession
from testkit.fake_redis_pipeline import FakePipeline

_ADMIN = {"username": "admin", "role": "admin", "user_id": "admin-1"}
_SECRET_VALUE = "clear-text-sentinel"  # pragma: allowlist secret
_URL = "/api/knowledge_base/connector_credentials"


class _Auth:
    __sensitive_fields__ = frozenset({"token"})


class _Connector:
    @classmethod
    def auth_schema(cls):
        return _Auth


class _Redis:
    def __init__(self, records):
        self.data = {f"connector:{cid}": json.dumps(rec) for cid, rec in records.items()}
        self.data["connector:c1:history"] = "[]"

    def scan_iter(self, match=None):
        return iter(list(self.data))

    def get(self, key):
        return self.data.get(key)

    def set(self, key, value):
        self.data[key] = value

    def pipeline(self):
        return FakePipeline(self)


class _Store:
    def __init__(self, held=True, value=_SECRET_VALUE):
        self.held = held
        self.value = value

    async def load(self, secret_id, sanitized, auth_cls, owner_id):
        if not self.held:
            raise LookupError("gone")
        if self.value is None:
            return dict(sanitized)  # the store holds nothing for this field
        return {**sanitized, "token": self.value}


def _record(connector_type="gitea", **overrides):
    base = {
        "connector_id": "c1",
        "connector_type": connector_type,
        "name": "n",
        "config": {"base_url": "https://git.example.org", "token": _SECRET_VALUE},
        "secret_id": "s1",
        "owner_id": "o1",
    }
    return {**base, **overrides}


@pytest.fixture
def world(monkeypatch):
    def build(records, held=True, value=_SECRET_VALUE):
        redis = _Redis(records)
        monkeypatch.setattr(scan, "get_redis_client", lambda database=None: redis)
        monkeypatch.setattr(scan, "get_credential_store", lambda: _Store(held, value))
        monkeypatch.setattr(
            scan.ConnectorRegistry,
            "get_registered_class",
            lambda name: _Connector if name == "gitea" else None,
        )
        return redis

    return build


def _client(session=None) -> TestClient:
    app = FastAPI()
    app.include_router(route.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: _ADMIN
    app.dependency_overrides[get_db_session] = lambda: session or FakeAsyncSession(assign_ids=uuid.uuid4)
    return TestClient(app)


def _as_admin():
    auth = MagicMock()
    auth.get_user_from_request.return_value = _ADMIN
    return canonical_resolver("auth_rbac.resolve_human_user", auth)


def test_the_scan_reports_counts_and_field_names_never_a_value(world):
    redis = world({"c1": _record(), "c2": _record(config={"token": ""}), "c3": _record("mystery")})
    before = dict(redis.data)

    with _as_admin():
        response = _client().get(f"{_URL}/scan")

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["scanned"], body["affected"], body["with_store_copy_count"]) == (3, 1, 1)
    assert body["findings"] == [
        {"connector_id": "c1", "connector_type": "gitea", "fields": ["token"], "has_secrets_store_copy": True}
    ]
    assert body["unscannable_ids"] == ["c3"], "an unregistered type is reported as unchecked, not as clean"
    assert _SECRET_VALUE not in response.text
    assert redis.data == before, "the scan is read-only"


def test_a_non_admin_is_refused_on_both_routes(world):
    world({"c1": _record()})
    auth = MagicMock()
    auth.get_user_from_request.return_value = {"username": "u2", "role": "user", "user_id": "u2"}

    with real_admin_gate(auth) as wire:
        client = wire(_client())
        assert client.get(f"{_URL}/scan").status_code in (401, 403)
        assert client.post(f"{_URL}/cleanup-requests", json={"connector_id": "c1"}).status_code in (401, 403)


def test_a_proposal_is_pending_names_rotation_and_rewrites_nothing(world, connector_chain):
    redis = world({"c1": _record()})
    before = dict(redis.data)
    session = FakeAsyncSession(assign_ids=uuid.uuid4)

    with _as_admin():
        response = _client(session).post(f"{_URL}/cleanup-requests", json={"connector_id": "c1"})

    assert response.status_code == 201, response.text
    approval = next(o for o in session.added if isinstance(o, Approval))
    assert approval.status == "pending" and approval.approval_type == "destructive_action"
    assert approval.context == {"action": "connector_credential_strip", "connector_id": "c1"}
    assert "rotate" in approval.description and _SECRET_VALUE not in approval.description
    assert redis.data == before, "proposing must not rewrite -- only an approved gate may (#17038)"


def test_a_record_without_a_secrets_store_copy_cannot_be_proposed(world):
    world({"c1": _record(secret_id=None)})
    with _as_admin():
        response = _client().post(f"{_URL}/cleanup-requests", json={"connector_id": "c1"})
    assert response.status_code == 409


def test_the_action_is_server_only_and_admin_decided():
    action.register_connector_credential_strip()
    assert approval_execution.is_server_only_action(action.ACTION)
    assert approval_execution.action_needs_elevated_approver(action.ACTION)


@pytest.fixture
def connector_chain(approval_chain: ApprovalChain) -> ApprovalChain:  # noqa: F811
    approval_chain.capture_audit("services.kb_cleanup_proposals.audit_log")
    action.register_connector_credential_strip()
    return approval_chain


async def _propose(session):
    return await route.propose_connector_credential_cleanup(
        route.ConnectorCredentialCleanupRequest(connector_id="c1"), current_user=_ADMIN, session=session
    )


async def _decide(session, proposal, approve):
    gate = ApprovalGateService(session)
    decide = gate.approve if approve else gate.reject
    await decide(uuid.UUID(proposal.approval_id), decided_by="alice", author_type="human", comment=None)


@pytest.mark.asyncio
async def test_only_an_approved_proposal_rewrites_the_record(world, connector_chain):
    redis = world({"c1": _record()})
    session = ApprovalClaimSession()
    proposal = await _propose(session)
    assert _SECRET_VALUE in redis.data["connector:c1"], "pending: untouched"

    await _decide(session, proposal, approve=True)

    stored = json.loads(redis.data["connector:c1"])
    assert "token" not in stored["config"] and stored["config"]["base_url"] == "https://git.example.org"
    assert stored["secret_id"] == "s1"
    assert any(isinstance(o, ApprovalComment) and "done" in o.body for o in session.added)
    assert "connector_credentials.strip" in connector_chain.operations


@pytest.mark.asyncio
async def test_a_rejected_proposal_rewrites_nothing(world, connector_chain):
    redis = world({"c1": _record()})
    session = ApprovalClaimSession()
    proposal = await _propose(session)

    await _decide(session, proposal, approve=False)

    assert _SECRET_VALUE in redis.data["connector:c1"]


@pytest.mark.asyncio
async def test_an_approved_strip_is_refused_when_the_secrets_store_lost_the_credential(world, connector_chain):
    redis = world({"c1": _record()}, held=False)
    done, reason = await scan.strip_sensitive_fields("c1")
    assert done is False and "secrets store" in reason
    assert _SECRET_VALUE in redis.data["connector:c1"], "the only remaining copy is never removed"


@pytest.mark.asyncio
async def test_an_equal_secrets_store_value_lets_the_field_be_stripped(world):
    redis = world({"c1": _record()})
    assert await scan.strip_sensitive_fields("c1") == (True, None)
    assert "token" not in json.loads(redis.data["connector:c1"])["config"]


@pytest.mark.asyncio
async def test_a_different_secrets_store_value_refuses_and_keeps_the_record_value(world):
    redis = world({"c1": _record()}, value="a-different-credential")  # pragma: allowlist secret
    done, reason = await scan.strip_sensitive_fields("c1")
    assert done is False and "token" in reason and "equal value" in reason
    assert json.loads(redis.data["connector:c1"])["config"]["token"] == _SECRET_VALUE


@pytest.mark.asyncio
async def test_a_missing_secrets_store_value_refuses_and_keeps_the_record_value(world):
    redis = world({"c1": _record()}, value=None)
    done, reason = await scan.strip_sensitive_fields("c1")
    assert done is False and "token" in reason
    assert json.loads(redis.data["connector:c1"])["config"]["token"] == _SECRET_VALUE


@pytest.mark.asyncio
async def test_a_write_between_the_validation_and_the_rewrite_is_not_overwritten(world, monkeypatch):
    """The record validated is the record rewritten: a concurrent edit makes the strip refuse, not clobber."""
    redis = world({"c1": _record()})
    real_holds = scan._secret_holds

    async def _holds_then_a_writer_edits(record, fields):
        reason = await real_holds(record, fields)
        edited = {**record, "name": "edited-by-a-concurrent-writer"}
        redis.data["connector:c1"] = json.dumps(edited)
        return reason

    monkeypatch.setattr(scan, "_secret_holds", _holds_then_a_writer_edits)
    done, reason = await scan.strip_sensitive_fields("c1")
    assert done is False and "changed" in reason
    stored = json.loads(redis.data["connector:c1"])
    assert stored["name"] == "edited-by-a-concurrent-writer" and stored["config"]["token"] == _SECRET_VALUE


@pytest.mark.asyncio
async def test_a_proposal_is_audit_logged_when_created(world, connector_chain, monkeypatch):
    world({"c1": _record()})
    rows = []

    async def _record_row(operation, **kwargs):
        rows.append((operation, kwargs))
        return True

    monkeypatch.setattr("services.kb_cleanup_proposals.audit_log", _record_row)
    proposal = await _propose(ApprovalClaimSession())
    operation, kwargs = rows[0]
    assert operation == "connector_credentials.strip_proposed"
    assert kwargs["details"] == {"approval_id": proposal.approval_id} and kwargs["durable"] is True


@pytest.mark.asyncio
async def test_no_audit_row_means_no_proposal(world, connector_chain, monkeypatch):
    world({"c1": _record()})

    async def _refused(operation, **kwargs):
        raise OSError("audit store down")

    monkeypatch.setattr("services.kb_cleanup_proposals.audit_log", _refused)
    session = ApprovalClaimSession()
    with pytest.raises(HTTPException) as caught:
        await _propose(session)
    assert caught.value.status_code == 503
    assert not [o for o in session.added if isinstance(o, Approval)]


@pytest.mark.asyncio
async def test_a_second_proposal_for_the_same_connector_returns_the_pending_one(world, connector_chain):
    world({"c1": _record()})
    session = ApprovalClaimSession()
    first = await _propose(session)
    second = await _propose(session)
    assert second.approval_id == first.approval_id
    assert len([a for a in connector_chain.operations if a.endswith("_proposed")]) == 1


def test_a_record_deleted_before_the_rewrite_gives_a_reason_not_a_crash(world):
    redis = world({"c1": _record()})
    del redis.data["connector:c1"]
    assert scan._rewrite("c1", ("token",), "stale") == "the connector record is gone"


@pytest.fixture
def import_runs(connector_chain, monkeypatch):
    """The vault-import action registered, with the copy itself recorded instead of performed."""
    runs = []

    async def _import(session):
        runs.append(session)
        return True, "2 added, 0 already in the vault, 0 failed"

    monkeypatch.setattr(vault_import, "import_legacy_credentials", _import)
    vault_import.register_connector_vault_import()
    return runs


async def _propose_import(session):
    return await route.propose_connector_vault_import(current_user=_ADMIN, session=session)


def test_the_vault_import_action_is_server_only_and_admin_decided():
    vault_import.register_connector_vault_import()
    assert approval_execution.is_server_only_action(vault_import.ACTION)
    assert approval_execution.action_needs_elevated_approver(vault_import.ACTION)


def test_the_vault_import_proposal_route_is_pending_and_copies_nothing(import_runs):
    session = FakeAsyncSession(assign_ids=uuid.uuid4)
    with _as_admin():
        response = _client(session).post(f"{_URL}/vault-import-requests")
    assert response.status_code == 201, response.text
    approval = next(o for o in session.added if isinstance(o, Approval))
    assert approval.status == "pending" and approval.approval_type == "destructive_action"
    assert approval.context == {"action": "connector_vault_import", "scope": "legacy_credential_store"}
    assert "deleted" in approval.description and import_runs == [], "proposing copies nothing (#17038)"


@pytest.mark.asyncio
async def test_only_an_approved_vault_import_runs_and_the_outcome_is_audited(import_runs, connector_chain):
    session = ApprovalClaimSession()
    proposal = await _propose_import(session)
    assert import_runs == [], "pending: nothing copied"

    await _decide(session, proposal, approve=True)

    assert len(import_runs) == 1
    assert any(isinstance(o, ApprovalComment) and "done" in o.body for o in session.added)
    assert "connector_credentials.vault_import" in connector_chain.operations


@pytest.mark.asyncio
async def test_a_rejected_vault_import_copies_nothing(import_runs):
    session = ApprovalClaimSession()
    proposal = await _propose_import(session)
    await _decide(session, proposal, approve=False)
    assert import_runs == []


@pytest.mark.asyncio
async def test_a_second_vault_import_proposal_returns_the_pending_one(import_runs):
    session = ApprovalClaimSession()
    first = await _propose_import(session)
    assert (await _propose_import(session)).approval_id == first.approval_id


@pytest.mark.asyncio
async def test_the_import_reports_counts_only_and_never_a_failure_detail(monkeypatch):
    from types import SimpleNamespace

    committed = []

    async def _commit():
        committed.append(True)

    async def _importer(session, **kwargs):
        return SimpleNamespace(
            imported=1,
            skipped_existing=2,
            failed=["row-9: decrypt failed (secret-detail)"],
            held_already={},
            clashes=[],
        )

    monkeypatch.setattr("autobot_shared.secrets_envelope.load_root_key", lambda: b"k")
    monkeypatch.setattr("services.sqlite_secrets_importer.import_sqlite_secrets", _importer)
    monkeypatch.setattr(
        "services.secrets_service.get_secrets_service", lambda: SimpleNamespace(db_path="legacy.db", cipher=object())
    )
    done, reason = await vault_import.import_legacy_credentials(SimpleNamespace(commit=_commit))
    assert done is False and reason == "1 added, 2 already in the vault, 1 failed" and committed == [True]


@pytest.mark.asyncio
async def test_rows_that_share_a_name_are_named_by_id_and_do_not_fail_the_import(monkeypatch):
    """#21899: a clash is recorded for a person on the approval; the run itself is done."""
    from types import SimpleNamespace

    from services.legacy_secret_names import NameClash, SecretImportReport

    async def _commit():
        return None

    async def _importer(session, **kwargs):
        return SecretImportReport(total=3, imported=1, clashes=[NameClash(("row-1", "row-2"))])

    monkeypatch.setattr("autobot_shared.secrets_envelope.load_root_key", lambda: b"k")
    monkeypatch.setattr("services.sqlite_secrets_importer.import_sqlite_secrets", _importer)
    monkeypatch.setattr(
        "services.secrets_service.get_secrets_service", lambda: SimpleNamespace(db_path="legacy.db", cipher=object())
    )
    done, reason = await vault_import.import_legacy_credentials(SimpleNamespace(commit=_commit))
    assert done is True
    assert reason.endswith("2 share a name and wait for a person (legacy ids: row-1, row-2)")


@pytest.mark.asyncio
async def test_the_import_is_refused_without_a_vault_root_key(monkeypatch):
    def _no_key():
        raise RuntimeError("unset")

    monkeypatch.setattr("autobot_shared.secrets_envelope.load_root_key", _no_key)
    done, reason = await vault_import.import_legacy_credentials(object())
    assert done is False and "root key" in reason
