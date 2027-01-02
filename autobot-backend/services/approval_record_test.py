# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one approval record: column validation, creation and resume dispatch (#13421 S1)."""

import uuid
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest

from autobot_shared.secret_redaction import redact_content
from autobot_shared.time_utils import now_utc
from models.approval import Approval, ApprovalSource
from services import approval_execution
from services.approval_gate_service import ApprovalGateService
from services.approval_record_fields import payload_hash_of, record_fields, stored_form
from testkit.approval_chain import approval_chain  # noqa: F401 -- fixture
from testkit.fake_async_session import FakeAsyncSession

pytestmark = pytest.mark.asyncio

_NOTIFY = ApprovalGateService._notify  # the chain fixture replaces the method with one that sends nothing


def _fields(**over):
    base = dict(source=None, risk_tier=None, expires_at=None, payload_hash=None, resume_ref=None, context=None)
    return record_fields(**{**base, **over})


@pytest.fixture(autouse=True)
def _isolated(approval_chain, monkeypatch):  # noqa: F811
    monkeypatch.setattr(approval_execution, "_RESUME_HANDLERS", {})


def _session(existing=None):
    """Mints uuid ids like the database would; every query answers *existing* (or nothing)."""
    return FakeAsyncSession(assign_ids=uuid.uuid4, default_result=[] if existing is None else [existing])


class TestRecordFields:
    def test_an_unsourced_approval_keeps_every_new_column_null(self):
        assert set(_fields().values()) == {None}

    def test_risk_tier_is_normalised_from_any_producer_vocabulary(self):
        assert _fields(source="agent_tool", risk_tier="HIGH", owner_user="alice")["risk_tier"] == "high"

    def test_a_sourced_approval_must_be_graded(self):
        with pytest.raises(ValueError, match="risk_tier"):
            _fields(source="agent_tool", owner_user="alice")

    def test_an_unknown_source_is_refused(self):
        with pytest.raises(ValueError):
            _fields(source="made_up", risk_tier="low", owner_user="alice")

    def test_a_sourced_approval_must_name_its_owner(self):
        with pytest.raises(ValueError, match="owner_user"):
            _fields(source="agent_tool", risk_tier="low")

    def test_owner_user_is_stripped_and_a_blank_owner_counts_as_missing(self):
        assert _fields(source="agent_tool", risk_tier="low", owner_user="  alice ")["owner_user"] == "alice"
        with pytest.raises(ValueError, match="owner_user"):
            _fields(source="agent_tool", risk_tier="low", owner_user="   ")

    def test_an_admin_only_source_may_have_no_owner(self):
        assert _fields(source="autoresearch", risk_tier="medium")["owner_user"] is None

    def test_owner_user_without_a_source_is_refused(self):
        with pytest.raises(ValueError, match="require a source"):
            _fields(owner_user="alice")

    def test_risk_tier_or_resume_ref_without_a_source_is_refused(self):
        with pytest.raises(ValueError, match="require a source"):
            _fields(risk_tier="low")
        with pytest.raises(ValueError, match="require a source"):
            _fields(resume_ref="x")

    def test_resume_ref_needs_a_registered_resume_handler(self):
        with pytest.raises(ValueError, match="no registered resume handler"):
            _fields(source="agent_tool", risk_tier="low", resume_ref="call-1", owner_user="alice")

    def test_resume_ref_is_accepted_once_the_source_has_a_handler(self):
        approval_execution.register_resume_handler("agent_tool", lambda a, s: None)
        assert (
            _fields(source="agent_tool", risk_tier="low", resume_ref="call-1", owner_user="alice")["resume_ref"]
            == "call-1"
        )

    def test_expiry_must_be_aware_and_in_the_future(self):
        with pytest.raises(ValueError, match="timezone-aware"):
            _fields(expires_at=now_utc().replace(tzinfo=None))
        with pytest.raises(ValueError, match="future"):
            _fields(expires_at=now_utc() - timedelta(seconds=1))
        later = now_utc() + timedelta(hours=1)
        assert _fields(expires_at=later)["expires_at"] == later

    def test_payload_hash_defaults_to_the_canonical_hash_of_the_context(self):
        a = _fields(source="workflow_plan", risk_tier="low", owner_user="alice", context={"b": 1, "a": 2})
        b = _fields(source="workflow_plan", risk_tier="low", owner_user="alice", context={"a": 2, "b": 1})
        assert a["payload_hash"] == b["payload_hash"] == payload_hash_of({"a": 2, "b": 1})
        assert len(a["payload_hash"]) == 64

    def test_a_supplied_payload_hash_wins(self):
        assert (
            _fields(source="workflow_plan", risk_tier="low", owner_user="alice", payload_hash="abc")["payload_hash"]
            == "abc"
        )


class TestCreateApproval:
    async def test_create_persists_the_record_columns(self):
        session = _session()
        svc = ApprovalGateService(session)
        approval = await svc.create_approval(
            title="t",
            approval_type="workflow_gate",
            context={"k": 1},
            source="plugin_capability",
            risk_tier="medium",
            owner_user="alice",
        )
        assert (approval.source, approval.risk_tier) == (ApprovalSource.PLUGIN_CAPABILITY.value, "medium")
        assert approval.payload_hash == payload_hash_of({"k": 1})

    async def test_create_without_the_new_fields_is_unchanged(self):
        approval = await ApprovalGateService(_session()).create_approval(title="t", approval_type="workflow_gate")
        assert (approval.source, approval.risk_tier, approval.payload_hash, approval.resume_ref) == (None,) * 4

    async def test_create_refuses_a_resume_ref_nothing_can_resume(self):
        with pytest.raises(ValueError):
            await ApprovalGateService(_session()).create_approval(
                title="t",
                approval_type="workflow_gate",
                source="agent_tool",
                risk_tier="low",
                resume_ref="c1",
                owner_user="alice",
            )


class TestStoredMasked:
    async def test_a_sourced_approval_stores_and_hashes_the_masked_form(self):
        key, password = "sk-" + "a1B2" * 8, "x" * 12  # pragma: allowlist secret
        context = {"api_key": key, "note": f"use {key}", "command": f"mysql --password={password}", "step_number": 2}

        approval = await ApprovalGateService(_session()).create_approval(
            title="t",
            approval_type="workflow_gate",
            description=f"run with password={password}",
            context=context,
            source="workflow_step",
            risk_tier="high",
            owner_user="alice",
        )

        stored = f"{approval.context} {approval.description}"
        assert key not in stored and password not in stored
        assert approval.context["step_number"] == 2
        assert approval.payload_hash == payload_hash_of(approval.context)
        assert approval.payload_hash != payload_hash_of(context)

    async def test_the_description_is_masked_for_a_key_that_has_no_name_beside_it(self):
        key = "sk-" + "a1B2" * 8

        approval = await ApprovalGateService(_session()).create_approval(
            title="t",
            approval_type="workflow_gate",
            description=f"use {key} for this run",
            source="workflow_step",
            risk_tier="high",
            owner_user="alice",
        )

        assert key not in approval.description

    def test_the_identifiers_a_reader_looks_up_stay_readable(self):
        name = "sk-" + "a1b2" * 8  # shaped like a key, and still the name of a skill  # pragma: allowlist secret
        context = {"skill_id": name, "session_id": name, "experiment_id": name, "reason": f"enable {name}"}

        stored = stored_form("skill_governance", None, context)[1]

        assert [stored[key] for key in ("skill_id", "session_id", "experiment_id")] == [name] * 3
        assert name not in stored["reason"]

    def test_the_id_of_the_person_a_request_is_for_stays_readable(self):
        person = "74e9871e-c21f-4185-bfc6-a9ad03325b05"  # mixed enough to be read as a key in free text
        context = {"action": "ai_line.set_line", "scope_kind": "user", "scope_id": person, "line": "autonomous"}

        assert redact_content(person) != person
        assert stored_form("agent_tool", None, context)[1] == context

    async def test_an_unsourced_approval_keeps_its_context_for_its_handler(self):
        context = {"session_id": "s1", "token": "x" * 12}

        approval = await ApprovalGateService(_session()).create_approval(
            title="t", approval_type="workflow_gate", context=context
        )

        assert approval.context == context


@pytest.mark.parametrize("source,seen", [("autoresearch", False), ("workflow_plan", True)])
async def test_an_owner_who_is_not_an_admin_opens_only_an_ordinary_source(monkeypatch, source, seen):
    row = Approval(source=source, owner_user="alice", context={})

    async def get(self, approval_id):
        return row

    monkeypatch.setattr(ApprovalGateService, "get", get)
    svc = ApprovalGateService(_session())

    assert (await svc.get_visible(uuid.uuid4(), viewer="alice", is_admin=False) is row) is seen
    assert await svc.get_visible(uuid.uuid4(), viewer="root", is_admin=True) is row


@pytest.mark.parametrize("source,only_id_and_status", [("autoresearch", True), ("workflow_step", False)])
async def test_the_global_event_of_an_admin_only_row_says_only_that_it_moved(monkeypatch, source, only_id_and_status):
    publish = AsyncMock()
    monkeypatch.setattr("events.bus.publish_event", publish)
    row = Approval(id=uuid.uuid4(), title="t", status="pending", source=source, requested_by_agent="autoresearch:s1")

    await _NOTIFY(ApprovalGateService(_session()), "approval_pending", row)

    channel, payload = publish.await_args.args[0], publish.await_args.kwargs["payload"]
    assert channel == "global"
    assert (payload == {"approval_id": str(row.id), "status": "pending"}) is only_id_and_status


def test_the_model_declares_the_five_nullable_columns():
    for name in ("source", "risk_tier", "expires_at", "payload_hash", "resume_ref", "owner_user"):
        assert Approval.__table__.c[name].nullable is True


@pytest.mark.parametrize("source", ["autoresearch", "skill_governance"])
async def test_a_row_nobody_can_revise_is_not_sent_back_for_revision(source, monkeypatch):
    transition = AsyncMock()
    monkeypatch.setattr(ApprovalGateService, "_transition", transition)
    service = ApprovalGateService(_session(Approval(source=source, status="pending")))

    with pytest.raises(ValueError, match="revision"):
        await service.request_revision(uuid.uuid4(), "root", author_type="human")

    transition.assert_not_awaited()


async def test_a_row_with_a_requester_is_still_sent_back_for_revision(monkeypatch):
    transition = AsyncMock()
    monkeypatch.setattr(ApprovalGateService, "_transition", transition)
    service = ApprovalGateService(_session(Approval(source="agent_tool", status="pending")))

    await service.request_revision(uuid.uuid4(), "root", author_type="human")

    transition.assert_awaited_once()
