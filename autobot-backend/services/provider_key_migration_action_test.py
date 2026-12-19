# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Approving the migration stores the named env keys in the vault, never overwrites or removes anything (#22614 AC4)."""

import os
import types
import uuid

import pytest
from sqlalchemy.exc import IntegrityError

from services import approval_execution
from services import provider_key_migration_action as action
from testkit.fake_async_session import FakeAsyncSession

_VALUE = "env-secret-value-22614"  # pragma: allowlist secret
_NAME = "VIRUSTOTAL_API_KEY"
_OTHER = "URLVOID_API_KEY"


class _Approval:
    """An approval whose ``id`` raises once expired, as a real ORM row does after a session rollback (MissingGreenlet)."""

    def __init__(self, **fields):
        self.__dict__.update(fields)
        self.expired = False

    @property
    def id(self):
        if self.expired:
            raise RuntimeError("MissingGreenlet: attribute expired by rollback")
        return self._id


class _ExpiringSession(FakeAsyncSession):
    """A session whose rollback expires the loaded approval and whose refresh reloads it (SQLAlchemy semantics)."""

    def __init__(self, approval):
        super().__init__()
        self.approval = approval
        self._loaded(approval)

    async def rollback(self):
        await super().rollback()
        self.approval.expired = True

    async def refresh(self, instance, *args, **kwargs):
        await super().refresh(instance, *args, **kwargs)
        instance.expired = False


def _approval(names, decider="verified"):
    """An approval; *decider* "verified" sets a verified decider id, None sets none (what an unverified route does)."""
    approval = _Approval(
        _id=uuid.uuid4(),
        decided_by_user="alice",  # a display name: never the actor
        requested_by_agent=str(uuid.uuid4()),  # a UUID, which must NOT be used as the actor either
        context={"action": action.ACTION, "names": names},
    )
    approval_execution.set_verified_decider(approval, uuid.uuid4() if decider == "verified" else decider)
    return approval


@pytest.fixture
def run(monkeypatch):
    """Run the handler with the vault faked: ``held`` names are already in it; ``captured`` records the writes."""
    captured, outcomes, kwargs_seen = {}, [], []
    held_names = set()

    async def _capture(_session, *, name, plaintext, created_by, create_only=False):
        kwargs_seen.append(create_only)
        if create_only and name in held_names:
            return False  # the real create-only path never rotates a held name
        captured[name] = (plaintext, created_by)
        return True

    async def _record(approval, session, *, operation, done, resource, summary, reason):
        _ = approval.id  # the real recorder reads it; raises when a rollback left it expired
        outcomes.append((operation, done, reason))

    def _go(approval, held=()):
        held_names.update(held)
        monkeypatch.setattr(action, "capture_provider_key", _capture)
        monkeypatch.setattr(action, "record_cleanup_outcome", _record)
        return _ExpiringSession(approval)

    return types.SimpleNamespace(go=_go, captured=captured, outcomes=outcomes, kwargs_seen=kwargs_seen)


@pytest.mark.asyncio
async def test_approval_stores_the_env_key_in_the_vault_and_leaves_the_environment_alone(monkeypatch, run):
    monkeypatch.setenv(_NAME, _VALUE)
    approval = _approval([_NAME])
    await action.execute_provider_key_migration(approval, run.go(approval))

    assert run.captured[_NAME][0] == _VALUE
    assert os.environ[_NAME] == _VALUE  # never removed or rewritten by code
    operation, done, reason = run.outcomes[0]
    assert operation == "provider_key.env_migration" and done is True
    assert f"migrated: {_NAME}" in reason and "NOT removed" in reason
    assert _VALUE not in reason


@pytest.mark.asyncio
async def test_a_key_the_vault_already_holds_is_never_overwritten(monkeypatch, run):
    monkeypatch.setenv(_NAME, _VALUE)
    approval = _approval([_NAME])
    await action.execute_provider_key_migration(approval, run.go(approval, held=(_NAME,)))
    assert run.captured == {} and f"skipped: {_NAME}" in run.outcomes[0][2]


@pytest.mark.asyncio
async def test_only_known_provider_keys_are_ever_migrated(monkeypatch, run):
    monkeypatch.setenv("PATH_LIKE_SECRET", _VALUE)
    approval = _approval(["PATH_LIKE_SECRET"])
    await action.execute_provider_key_migration(approval, run.go(approval))
    assert run.captured == {}


@pytest.mark.asyncio
async def test_one_failing_key_is_named_and_does_not_stop_the_others(monkeypatch, run):
    monkeypatch.setenv(_NAME, _VALUE)
    monkeypatch.setenv(_OTHER, _VALUE)
    approval = _approval([_NAME, _OTHER])
    session = run.go(approval)

    async def _flaky(_session, *, name, plaintext, created_by, create_only=False):
        if name == _NAME:
            raise RuntimeError("vault down")
        run.captured[name] = plaintext
        return True  # the real capture returns True once it has stored the key

    monkeypatch.setattr(action, "capture_provider_key", _flaky)
    with pytest.raises(RuntimeError, match=_NAME):  # the completion event must say failed, not done
        await action.execute_provider_key_migration(approval, session)

    _op, done, reason = run.outcomes[0]
    assert done is False and f"failed: {_NAME}" in reason and f"migrated: {_OTHER}" in reason
    # only the migrated key is named as safe to remove; the failed one is to be kept and retried
    assert f"remove only the migrated keys ({_OTHER})" in reason
    assert f"keep the environment values of the failed keys ({_NAME})" in reason


@pytest.mark.asyncio
async def test_no_verified_decider_changes_nothing_and_says_so(monkeypatch, run):
    monkeypatch.setenv(_NAME, _VALUE)
    approval = _approval([_NAME], decider=None)
    with pytest.raises(approval_execution.ActionRefused):  # the completion event reports refused
        await action.execute_provider_key_migration(approval, run.go(approval))
    assert run.captured == {}
    _op, done, reason = run.outcomes[0]
    assert done is False and "no verified human decider" in reason


@pytest.mark.asyncio
async def test_the_vault_write_is_attributed_to_the_verified_decider(monkeypatch, run):
    monkeypatch.setenv(_NAME, _VALUE)
    approval = _approval([_NAME])
    await action.execute_provider_key_migration(approval, run.go(approval))
    assert run.captured[_NAME][1] == approval_execution.verified_decider(approval)


def test_the_handler_is_registered_server_only_and_admin_only():
    action.register_provider_key_migration()
    assert approval_execution._PROPOSERS[action.ACTION] == action.PROPOSED_BY
    assert action.ACTION in approval_execution._SERVER_ONLY and action.ACTION in approval_execution._ADMIN_ONLY


@pytest.mark.asyncio
async def test_migration_only_ever_creates_never_rotates(monkeypatch, run):
    monkeypatch.setenv(_NAME, _VALUE)
    approval = _approval([_NAME])
    await action.execute_provider_key_migration(approval, run.go(approval))
    assert run.kwargs_seen == [True]  # the default path rotates a held key


@pytest.mark.asyncio
@pytest.mark.parametrize(("held_after", "label", "done_expected"), [(True, "skipped", True), (False, "failed", False)])
async def test_an_integrity_error_is_skipped_only_when_another_writer_now_holds_the_name(
    monkeypatch, run, held_after, label, done_expected
):
    """A lost unique-name race is skipped; any other constraint violation (FK, NOT NULL) is a failure."""
    monkeypatch.setenv(_NAME, _VALUE)
    approval = _approval([_NAME])
    session = run.go(approval)

    async def _conflict(_session, **_kw):
        raise IntegrityError("insert", {}, Exception("constraint"))

    async def _held(_session, _name):
        return uuid.uuid4() if held_after else None

    monkeypatch.setattr(action, "capture_provider_key", _conflict)
    monkeypatch.setattr(action, "_find_system_secret_id", _held)
    if done_expected:
        await action.execute_provider_key_migration(approval, session)
    else:
        with pytest.raises(RuntimeError):
            await action.execute_provider_key_migration(approval, session)

    _op, done, reason = run.outcomes[0]
    assert done is done_expected and f"{label}: {_NAME}" in reason
    assert session.rollbacks == 1


@pytest.mark.asyncio
async def test_the_approval_is_refreshed_after_a_rollback_so_the_outcome_can_be_recorded(monkeypatch, run):
    monkeypatch.setenv(_NAME, _VALUE)
    approval = _approval([_NAME])
    session = run.go(approval)

    async def _boom(_session, **_kw):
        raise RuntimeError("vault down")

    monkeypatch.setattr(action, "capture_provider_key", _boom)
    with pytest.raises(RuntimeError):  # raised after the record; the recorder itself raises on an expired approval
        await action.execute_provider_key_migration(approval, session)

    assert session.rollbacks == 1 and session.refreshed == [approval]
    assert run.outcomes[0][1] is False and f"failed: {_NAME}" in run.outcomes[0][2]
