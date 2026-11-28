# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The shared UserService's merged hunks (#15068).

Each test pins one decision recorded in the module docstrings: the two hooks are
no-ops by default, ``change_password`` writes the UNION of both forks' audit keys,
and ``delete_user`` keeps the backend's fail-closed reassignment on hard delete.
A role change queues the token revocation marker (#20346).
"""

import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import fakeredis.aioredis
import pytest

from autobot_shared.db_session import POST_COMMIT_CALLBACKS, _run_post_commit_callbacks
from autobot_shared.user_management import password_epoch, user_service_access, user_service_lifecycle
from autobot_shared.user_management.base_service import TenantContext
from autobot_shared.user_management.models.audit import IdentityAuditAction
from autobot_shared.user_management.password_epoch import (
    DEACTIVATION_EPOCH_LEAD_SECONDS,
    PasswordEpochMark,
    is_token_revoked_by_password_change,
)
from autobot_shared.user_management.user_service import UserService
from autobot_shared.user_management.user_service_errors import DuplicateUserError, UserServiceError


class _Bound(UserService):
    user_model = MagicMock()


class _WithHooks(_Bound):
    async def invalidate_other_sessions(self, user_id, current_token):
        return 3

    async def reassign_memory(self, user_id, reassign_to):
        raise RuntimeError("store down")


def _service(cls=_Bound):
    session = MagicMock()
    session.flush = AsyncMock()
    session.delete = AsyncMock()
    svc = cls(session, TenantContext())
    user = MagicMock(username="alice", password_hash=None)
    svc.get_user = AsyncMock(return_value=user)
    svc._audit_log = AsyncMock()
    svc._guard_last_admin = AsyncMock()  # the last-admin guard has its own tests (#21018)
    return svc


def test_an_unbound_subclass_fails_at_construction():
    with pytest.raises(TypeError, match="user_model"):
        UserService(MagicMock(), TenantContext())


def test_duplicate_user_error_carries_its_field():
    err = DuplicateUserError("taken", field="email")
    assert err.field == "email" and isinstance(err, UserServiceError)


@pytest.mark.asyncio
async def test_hooks_are_no_ops_by_default():
    svc = _service()
    assert await svc.invalidate_other_sessions(uuid.uuid4(), None) == 0
    assert await svc.reassign_memory(uuid.uuid4(), uuid.uuid4()) == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("cls,expected_invalidated", [(_Bound, 0), (_WithHooks, 3)])
async def test_change_password_audits_the_union_of_both_forks_keys(cls, expected_invalidated):
    svc = _service(cls)
    with patch.object(user_service_lifecycle, "set_password_epoch", AsyncMock(return_value=1234)) as epoch:
        assert await svc.change_password(uuid.uuid4(), None, "new-secret", require_current=False)
    epoch.assert_awaited_once_with("alice", in_redis=False)
    action, _rtype, _rid, details = svc._audit_log.await_args.args
    assert action == IdentityAuditAction.PASSWORD_CHANGED
    assert details == {
        "method": "user_initiated",
        "sessions_revoked_from": 1234,
        "sessions_invalidated": expected_invalidated,
    }


@pytest.mark.asyncio
async def test_a_failed_reassignment_aborts_a_hard_delete():
    svc = _service(_WithHooks)
    with pytest.raises(RuntimeError, match="store down"):
        await svc.delete_user(uuid.uuid4(), hard_delete=True, reassign_to=uuid.uuid4())
    svc.session.delete.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_failed_reassignment_does_not_block_a_soft_delete():
    svc = _service(_WithHooks)
    assert await svc.delete_user(uuid.uuid4(), hard_delete=False, reassign_to=uuid.uuid4())
    details = svc._audit_log.await_args.args[3]
    assert details["hard_delete"] is False and details["reassign_counts"] == {}


def _role_service(existing_assignment):
    """A service whose role-assignment lookup finds *existing_assignment*; caches and audit are out of scope."""
    svc = _service()
    svc._find_user_role = AsyncMock(return_value=existing_assignment)
    svc._clear_permission_cache = AsyncMock()
    svc.session.add = MagicMock()
    return svc


@pytest.mark.asyncio
async def test_revoking_a_held_role_queues_the_marker_that_voids_earlier_tokens():
    """A demotion writes the epoch; lead 1 so a token minted in the second of the change is void too (#20346)."""
    svc = _role_service(MagicMock())
    with patch.object(user_service_access, "defer_until_commit") as defer:
        assert await svc.revoke_role(uuid.uuid4(), uuid.uuid4())
    defer.assert_called_once_with(
        svc.session, PasswordEpochMark("alice", DEACTIVATION_EPOCH_LEAD_SECONDS, False), scope=True
    )


@pytest.mark.asyncio
async def test_a_login_revocation_uses_the_lead_its_caller_names():
    svc = _role_service(MagicMock())
    with patch.object(user_service_access, "defer_until_commit") as defer:
        await svc.revoke_role(uuid.uuid4(), uuid.uuid4(), epoch_lead_seconds=0)
    defer.assert_called_once_with(svc.session, PasswordEpochMark("alice", 0, False), scope=True)


@pytest.mark.asyncio
async def test_a_grant_queues_nothing_and_needs_no_commit_scope():
    """A grant never voids tokens, and a plain session (seeding, first-admin linking) must not raise (#20346)."""
    svc = _role_service(None)
    svc.session.info = {}  # no POST_COMMIT_CALLBACKS list: queueing would raise NoCommitScopeError
    assert await svc.assign_role(uuid.uuid4(), uuid.uuid4())
    assert POST_COMMIT_CALLBACKS not in svc.session.info


@pytest.mark.asyncio
async def test_a_revoke_that_changed_nothing_queues_no_marker():
    svc = _role_service(None)
    with patch.object(user_service_access, "defer_until_commit") as defer:
        assert not await svc.revoke_role(uuid.uuid4(), uuid.uuid4())
    defer.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "lead,old_iat,new_iat", [(DEACTIVATION_EPOCH_LEAD_SECONDS, 1000, 1002), (0, 999, 1000)]
)
async def test_a_demoted_superadmins_old_token_is_refused_and_a_relogin_token_is_not(lead, old_iat, new_iat):
    """AC1 end to end: demote through the service, run the post-commit callbacks, check the real epoch rule.

    Lead 1 (admin routes): epoch 1001, the token minted in the second of the change is void, a re-login after it
    passes. Lead 0 (login sync, mint after the mark): epoch 1000, an earlier token is void, the login's own passes.
    """
    svc = _role_service(MagicMock())
    svc.session.info = {POST_COMMIT_CALLBACKS: []}
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    superadmin = {"sub": "alice", "role": "superadmin"}
    with (
        patch("autobot_shared.user_management.password_epoch.get_async_redis_client", AsyncMock(return_value=redis)),
        patch.object(password_epoch.time, "time", return_value=1000.4),
    ):
        assert await svc.revoke_role(uuid.uuid4(), uuid.uuid4(), epoch_lead_seconds=lead)
        await _run_post_commit_callbacks(svc.session)  # the commit happened; this is what runs after it
        assert await is_token_revoked_by_password_change({**superadmin, "iat": old_iat}) is True
        assert await is_token_revoked_by_password_change({**superadmin, "iat": new_iat}) is False


@pytest.mark.asyncio
async def test_a_role_change_for_an_unknown_user_queues_no_marker():
    svc = _service()
    svc.get_user = AsyncMock(return_value=None)
    with patch.object(user_service_access, "defer_until_commit") as defer:
        await svc.queue_role_change_revocation(uuid.uuid4())
    defer.assert_not_called()
