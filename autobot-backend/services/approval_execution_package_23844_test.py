# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A package's approval handlers leave with it; the limits on its approvals stay (#23844)."""

import uuid
from types import SimpleNamespace

import pytest

from autobot_shared.plugin_attribution import registering_for_plugin, reverse_recorded
from autobot_shared.plugin_sdk.base import PluginRegistry, PluginStatus
from models.approval import ApprovalStatus
from services import approval_execution as ae

PACKAGE = "approvals-23844"
OTHER = "other-23844"
ACTION = "package_action_23844"


async def _handler(approval, session):
    return None


@pytest.fixture(autouse=True)
def package(monkeypatch):
    """A stand-in for the loaded package, whose status the test sets."""
    plugin = SimpleNamespace(status=PluginStatus.ENABLED)
    monkeypatch.setitem(PluginRegistry._plugins, PACKAGE, plugin)
    for name in ("_REGISTRY", "_PROPOSERS", "_DECLINED_HANDLERS", "_RESUME_HANDLERS", "_FREE_TEXT_KEYS"):
        monkeypatch.setattr(ae, name, {})
    for name in ("_DECISION_REVIEWS", "_PACKAGE_OWNERS"):
        monkeypatch.setattr(ae, name, {})
    for name in ("_SERVER_ONLY", "_ADMIN_ONLY"):
        monkeypatch.setattr(ae, name, set())
    yield plugin
    reverse_recorded(PACKAGE)
    reverse_recorded(OTHER)


def _register(package, **options):
    with registering_for_plugin(package):
        ae.register_post_approval_action(ACTION, _handler, proposed_by="some.module", **options)


def test_the_handlers_go_and_the_limits_stay():
    _register(PACKAGE, server_only=True, admin_only=True, on_declined=_handler)
    with registering_for_plugin(PACKAGE):
        ae.register_resume_handler("package_source", _handler)
    ae.register_resume_handler("base_source", _handler)

    assert reverse_recorded(PACKAGE) == []

    assert not ae.is_registered_action(ACTION)
    assert ACTION not in ae.registered_action_proposers()
    assert ACTION not in ae._DECLINED_HANDLERS
    assert not ae.is_registered_resume_source("package_source")
    assert ae.is_registered_resume_source("base_source")
    assert ae.is_server_only_action(ACTION)
    assert ae.action_needs_elevated_approver(ACTION)


def test_what_was_reviewed_stays_frozen_after_the_unload():
    _register(PACKAGE, free_text_keys=frozenset({"note"}))
    reverse_recorded(PACKAGE)

    old = {"action": ACTION, "target": "a", "note": "x"}
    assert ae.context_change_violation(old, {**old, "target": "b"}) == "context.target"
    assert ae.context_change_violation(old, {**old, "note": "y"}) is None


def test_a_package_cannot_take_a_name_of_the_base():
    ae.register_post_approval_action(ACTION, _handler, proposed_by="base.module")
    ae.register_resume_handler("base_source", _handler)

    with pytest.raises(PermissionError):
        _register(PACKAGE)
    with registering_for_plugin(PACKAGE), pytest.raises(PermissionError):
        ae.register_resume_handler("base_source", _handler)

    assert ae.registered_action_proposers()[ACTION] == "base.module"


def test_a_name_stays_with_its_package_after_the_unload():
    _register(PACKAGE)
    reverse_recorded(PACKAGE)

    with pytest.raises(PermissionError):
        _register(OTHER)
    _register(PACKAGE)
    assert ae.is_registered_action(ACTION)


def test_a_name_the_base_took_over_is_not_removed_with_the_package():
    _register(PACKAGE)
    ae.register_post_approval_action(ACTION, _handler, proposed_by="base.module")

    reverse_recorded(PACKAGE)

    assert ae.is_registered_action(ACTION)


@pytest.mark.asyncio
async def test_declining_after_the_unload_is_recorded(monkeypatch):
    recorded = []

    async def record(approval, session, *, action, reason):
        recorded.append((action, reason))

    monkeypatch.setattr(ae, "_record_dispatch_failure", record)
    approval = SimpleNamespace(id=uuid.uuid4(), context={"action": ACTION}, status=ApprovalStatus.REJECTED.value)
    _register(PACKAGE)
    await ae.release_declined_action(approval, None)
    assert recorded == []

    reverse_recorded(PACKAGE)
    await ae.release_declined_action(approval, None)

    assert [action for action, _ in recorded] == [f"declined:{ACTION}"]
    assert "not loaded" in recorded[0][1]


def test_the_base_taking_over_a_name_drops_the_packages_declined_handler_and_review():
    async def review(approval, session):
        return False

    _register(PACKAGE, on_declined=_handler, review=review)

    ae.register_post_approval_action(ACTION, _handler, proposed_by="base.module")

    assert ACTION not in ae._DECLINED_HANDLERS
    assert ACTION not in ae._DECISION_REVIEWS


@pytest.mark.asyncio
async def test_no_handler_of_a_disabled_package_runs_and_that_is_recorded(package, monkeypatch):
    ran, recorded = [], []

    async def handler(approval, session):
        ran.append(approval.status)

    async def record(approval, session, *, action, reason):
        recorded.append((action, reason))

    monkeypatch.setattr(ae, "_record_dispatch_failure", record)
    with registering_for_plugin(PACKAGE):
        ae.register_post_approval_action(ACTION, handler, proposed_by="some.module", on_declined=handler)
        ae.register_resume_handler("package_source", handler)

    async def decide():
        approved = SimpleNamespace(id=uuid.uuid4(), source="package_source", resume_ref="r", status="approved")
        declined = SimpleNamespace(id=uuid.uuid4(), context={"action": ACTION}, status=ApprovalStatus.REJECTED.value)
        outcome = await ae._dispatch_action(approved, None, ACTION, None)
        await ae.resume_decided_approval(approved, None)
        await ae.release_declined_action(declined, None)
        return outcome

    package.status = PluginStatus.DISABLED
    assert await decide() == (ae.OUTCOME_FAILED, ae.REASON_NO_HANDLER)
    assert ran == []
    assert [action for action, _ in recorded] == [ACTION, "resume:package_source", f"declined:{ACTION}"]
    assert all("not enabled" in reason for _, reason in recorded)

    package.status = PluginStatus.ENABLED
    assert await decide() == (ae.OUTCOME_DONE, None)
    assert len(ran) == 3


@pytest.mark.asyncio
async def test_an_action_that_is_not_loaded_cannot_be_approved():
    """As after a restart without the package: neither its limits nor its review are known."""
    approval = SimpleNamespace(id=uuid.uuid4(), context={"action": ACTION})

    with pytest.raises(ae.ActionUnavailable) as refused:
        await ae.review_decision(approval, None, uuid.uuid4())

    assert "cannot be approved" in refused.value.public_detail


@pytest.mark.asyncio
@pytest.mark.parametrize("unloaded", [False, True])
async def test_the_review_of_a_stopped_package_does_not_run_and_the_approval_is_refused(package, unloaded):
    ran = []

    async def review(approval, session):
        ran.append(approval)
        return False

    _register(PACKAGE, review=review)
    if unloaded:
        reverse_recorded(PACKAGE)
    else:
        package.status = PluginStatus.DISABLED

    with pytest.raises(ae.ActionUnavailable):
        await ae.review_decision(SimpleNamespace(id=uuid.uuid4(), context={"action": ACTION}), None, uuid.uuid4())

    assert ran == []
