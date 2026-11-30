# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Nothing removes the last active platform admin (#21018).

The guard runs real SQL against a real (file-backed SQLite) database through the real
``ensure_not_last_platform_admin`` and the real ``UserService`` lifecycle methods. SQLite has no row
locks, so the harness gives ``SELECT ... FOR UPDATE`` the one property that matters here: a second
transaction's locking read waits until the first commits, then reads the committed rows. The
production statement is asserted to compile to ``FOR UPDATE`` on PostgreSQL, so the harness and the
production query cannot drift apart.
"""

import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import Boolean, DateTime, String, Uuid, select, update
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from api.schemas_admin_status import AdminStatusRequest
from api.user_management.admin_status import set_admin_status
from api.user_management.users import deactivate_user, delete_user
from autobot_shared.db_session import POST_COMMIT_CALLBACKS
from autobot_shared.user_management.base_service import TenantContext
from autobot_shared.user_management.last_platform_admin import (
    LAST_PLATFORM_ADMIN_CODE,
    LAST_PLATFORM_ADMIN_RETRY_CODE,
    LastPlatformAdminError,
    LastPlatformAdminRetry,
    ensure_not_last_platform_admin,
    lock_active_platform_admin_ids,
    lock_platform_admin_rows,
    refuse_last_platform_admin,
)
from autobot_shared.user_management.models.audit import IdentityAuditAction
from autobot_shared.user_management.user_service import UserService


class _Base(DeclarativeBase):
    pass


class _User(_Base):
    __tablename__ = "users"
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    username: Mapped[str] = mapped_column(String)
    is_platform_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    deleted_at: Mapped[object] = mapped_column(DateTime, nullable=True)
    # the soft-delete and deactivation bump reads it (#20443)
    org_id: Mapped[object] = mapped_column(Uuid, nullable=True)


#: A harness lock held by a failed session must fail the test, not hang it.
_ROW_LOCK_TIMEOUT_SECONDS = 10


def _with_row_lock(session: AsyncSession, row_lock: asyncio.Lock) -> AsyncSession:
    """Give *session* the FOR UPDATE contract: a locking read waits for the previous holder to commit."""
    held = False
    real_execute, real_commit, real_rollback = session.execute, session.commit, session.rollback

    async def execute(statement, *args, **kwargs):
        nonlocal held
        if getattr(statement, "_for_update_arg", None) is not None and not held:
            await asyncio.wait_for(row_lock.acquire(), timeout=_ROW_LOCK_TIMEOUT_SECONDS)
            held = True
        return await real_execute(statement, *args, **kwargs)

    def release() -> None:
        nonlocal held
        if held:
            held = False
            row_lock.release()

    async def finish(real):
        try:
            await real()
        finally:
            release()

    session.execute = execute  # type: ignore[method-assign]
    session.commit = lambda: finish(real_commit)  # type: ignore[method-assign]
    session.rollback = lambda: finish(real_rollback)  # type: ignore[method-assign]
    return session


@pytest_asyncio.fixture
async def maker(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'users.db'}")  # canonical: ignore py-adhoc-db-engine
    async with engine.begin() as conn:
        await conn.run_sync(_Base.metadata.create_all)
    row_lock = asyncio.Lock()

    def make() -> AsyncSession:
        return _with_row_lock(AsyncSession(engine, expire_on_commit=False), row_lock)

    yield make
    await engine.dispose()


async def _seed(maker, admins: int, others: int = 0) -> list[uuid.UUID]:
    ids = []
    async with maker() as session:
        for index in range(admins + others):
            ids.append(uuid.uuid4())
            session.add(_User(id=ids[-1], username=f"u{index}", is_platform_admin=index < admins))
        await session.commit()
    return ids


class _Svc(UserService):
    user_model = _User


def _service(session) -> _Svc:
    svc = _Svc(session, TenantContext())
    session.info[POST_COMMIT_CALLBACKS] = []
    svc._audits = []

    async def write_audit(action, _type, resource_id, details, outcome="success") -> None:
        svc._audits.append((action, resource_id, details, outcome))

    svc._audit_log = AsyncMock(side_effect=write_audit)
    svc._admin_transitions = AsyncMock(return_value=[])
    svc.reassign_sessions = AsyncMock(return_value={})
    return svc


def _wire(svc: _Svc) -> _Svc:
    async def get_user(user_id, include_deleted=False):
        return await svc.session.get(_User, user_id)

    svc.get_user = get_user
    return svc


def test_the_production_query_locks_the_target_and_the_active_admins_in_one_id_ordered_statement():
    session = MagicMock()
    captured = []

    async def run(statement):
        captured.append(statement)
        return MagicMock(scalars=lambda: MagicMock(all=lambda: []))

    session.execute = run
    asyncio.run(lock_platform_admin_rows(session, _User, uuid.uuid4()))
    sql = str(captured[0].compile(dialect=postgresql.dialect()))
    assert "FOR UPDATE" in sql and "ORDER BY users.id" in sql
    assert captured[0].get_execution_options().get("populate_existing") is True
    assert "is_platform_admin IS true" in sql and "deleted_at IS NULL" in sql and "users.id = " in sql


@pytest.mark.asyncio
async def test_a_target_that_is_not_an_active_admin_passes_but_still_takes_the_one_lock(maker):
    """It is locked with the admins in the one id-ordered statement, so a concurrent promotion cannot slip past."""
    _admin, plain = await _seed(maker, 1, 1)
    async with maker() as session:
        statements = []
        real = session.execute

        async def spy(statement, *args, **kwargs):
            statements.append(statement)
            return await real(statement, *args, **kwargs)

        session.execute = spy
        await ensure_not_last_platform_admin(session, _User, plain)
        await ensure_not_last_platform_admin(session, _User, uuid.uuid4())  # a missing user too
    assert len(statements) == 2 and all(getattr(s, "_for_update_arg", None) is not None for s in statements)


@pytest.mark.asyncio
@pytest.mark.parametrize("sqlstate", ["40P01", "40001"])
async def test_a_deadlock_or_serialization_failure_is_a_retry_not_a_refusal_and_rolls_back(sqlstate):
    session = MagicMock(rollback=AsyncMock())
    session.execute = AsyncMock(side_effect=DBAPIError("stmt", {}, SimpleNamespace(sqlstate=sqlstate)))
    with pytest.raises(LastPlatformAdminRetry) as caught:
        await ensure_not_last_platform_admin(session, _User, uuid.uuid4())
    assert caught.value.status_code == 503 and caught.value.code == LAST_PLATFORM_ADMIN_RETRY_CODE
    session.rollback.assert_awaited_once()


@pytest.mark.asyncio
async def test_any_other_database_error_is_not_turned_into_a_refusal():
    session = MagicMock(rollback=AsyncMock())
    session.execute = AsyncMock(side_effect=DBAPIError("stmt", {}, SimpleNamespace(sqlstate="23505")))
    with pytest.raises(DBAPIError):
        await ensure_not_last_platform_admin(session, _User, uuid.uuid4())
    session.rollback.assert_not_awaited()


@pytest.mark.asyncio
async def test_demoting_the_only_admin_is_refused_and_the_row_is_unchanged(maker):
    (admin,) = await _seed(maker, 1)
    async with maker() as session:
        svc = _wire(_service(session))
        with pytest.raises(LastPlatformAdminError) as caught:
            await svc.set_platform_admin(admin, False)
    assert caught.value.status_code == 409 and caught.value.code == LAST_PLATFORM_ADMIN_CODE
    async with maker() as session:
        assert (await session.get(_User, admin)).is_platform_admin is True


@pytest.mark.asyncio
async def test_deactivating_the_only_admin_is_refused(maker):
    admin, *_ = await _seed(maker, 1, 2)
    async with maker() as session:
        with pytest.raises(LastPlatformAdminError):
            await _wire(_service(session)).deactivate_user(admin)
    async with maker() as session:
        assert (await session.get(_User, admin)).is_active is True


@pytest.mark.asyncio
@pytest.mark.parametrize("hard_delete", [False, True])
async def test_deleting_the_only_admin_is_refused(maker, hard_delete):
    admin, _plain = await _seed(maker, 1, 1)
    async with maker() as session:
        with pytest.raises(LastPlatformAdminError):
            await _wire(_service(session)).delete_user(admin, hard_delete=hard_delete)
    async with maker() as session:
        row = await session.get(_User, admin)
        assert row is not None and row.deleted_at is None and row.is_active is True


@pytest.mark.asyncio
async def test_with_two_admins_one_demotion_deactivation_and_deletion_each_succeed(maker):
    """The control: the refusals above come from the guard, not from the harness."""
    first, second, third = await _seed(maker, 3)
    async with maker() as session:
        svc = _wire(_service(session))
        assert (await svc.set_platform_admin(first, False)).changed is True
        await svc.deactivate_user(second)
        await session.commit()
    async with maker() as session:
        with pytest.raises(LastPlatformAdminError):  # now third is the only one left
            await _wire(_service(session)).delete_user(third)


@pytest.mark.asyncio
@pytest.mark.parametrize("hard_delete", [False, True])
async def test_with_two_active_admins_deleting_one_succeeds_and_the_other_survives(maker, hard_delete):
    """The control for the delete refusals: with a second active admin the same delete goes through."""
    first, second = await _seed(maker, 2)
    async with maker() as session:
        svc = _wire(_service(session))
        svc._queue_membership_epoch_bumps = AsyncMock()  # reads the membership tables, which this harness lacks
        await svc.delete_user(first, hard_delete=hard_delete)
        await session.commit()
    async with maker() as session:
        gone = await session.get(_User, first)
        assert gone is None if hard_delete else gone.deleted_at is not None
        survivor = await session.get(_User, second)
        assert survivor.deleted_at is None and survivor.is_active is True and survivor.is_platform_admin is True


@pytest.mark.asyncio
async def test_a_user_who_is_not_an_admin_is_never_guarded(maker):
    _, plain = await _seed(maker, 1, 1)
    async with maker() as session:
        svc = _wire(_service(session))
        await svc.deactivate_user(plain)
        await svc.delete_user(plain)


@pytest.mark.asyncio
async def test_an_inactive_admin_does_not_count_as_a_second_admin(maker):
    first, second = await _seed(maker, 2)
    async with maker() as session:
        await session.execute(update(_User).where(_User.id == second).values(is_active=False))
        await session.commit()
    async with maker() as session:
        with pytest.raises(LastPlatformAdminError):
            await ensure_not_last_platform_admin(session, _User, first)


@pytest.mark.asyncio
async def test_concurrent_demotion_of_the_last_two_admins_lets_exactly_one_through(maker):
    first, second = await _seed(maker, 2)
    started = asyncio.Event()

    async def demote(admin: uuid.UUID) -> bool:
        async with maker() as session:
            try:
                await ensure_not_last_platform_admin(session, _User, admin)
            except LastPlatformAdminError:
                await session.rollback()
                return False
            started.set()
            await asyncio.sleep(0.05)  # the window in which the other would read the stale 2
            await session.execute(update(_User).where(_User.id == admin).values(is_platform_admin=False))
            await session.commit()
            return True

    outcomes = await asyncio.gather(demote(first), demote(second))
    assert sorted(outcomes) == [False, True]
    async with maker() as session:
        remaining = (await session.execute(select(_User.id).where(_User.is_platform_admin.is_(True)))).scalars().all()
    assert len(remaining) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("call", "action", "attempt"),
    [
        (lambda s, a: s.set_platform_admin(a, False), IdentityAuditAction.PLATFORM_ADMIN_CHANGED, "demote"),
        (lambda s, a: s.deactivate_user(a), IdentityAuditAction.USER_DEACTIVATED, "deactivate"),
        (lambda s, a: s.delete_user(a), IdentityAuditAction.USER_DELETED, "delete"),
    ],
)
async def test_each_refusal_is_audited_as_denied(maker, call, action, attempt):
    (admin,) = await _seed(maker, 1)
    async with maker() as session:
        svc = _wire(_service(session))
        with pytest.raises(LastPlatformAdminError):
            await call(svc, admin)
    assert svc._audits == [(action, admin, {"attempt": attempt, "reason": LAST_PLATFORM_ADMIN_CODE}, "denied")]


@pytest.mark.asyncio
async def test_the_route_answers_409_with_the_stable_code_and_commits_the_refusal(maker):
    """Self-demotion is the same path: the caller is the only admin, so it is refused."""
    (admin,) = await _seed(maker, 1)
    async with maker() as session:
        svc = _wire(_service(session))
        session.commit = AsyncMock()
        with pytest.raises(HTTPException) as caught:
            await set_admin_status(admin, AdminStatusRequest(is_platform_admin=False), svc)
    assert caught.value.status_code == 409
    assert caught.value.detail["code"] == LAST_PLATFORM_ADMIN_CODE
    session.commit.assert_awaited_once()  # the denied audit row is not lost to the rollback


@pytest.mark.asyncio
async def test_self_demotion_succeeds_when_another_active_admin_exists(maker):
    caller, _other = await _seed(maker, 2)
    async with maker() as session:
        svc = _wire(_service(session))
        session.info[POST_COMMIT_CALLBACKS] = []
        result = await svc.set_platform_admin(caller, False)
    assert result.changed is True


@pytest.mark.asyncio
async def test_refuse_returns_the_409_after_committing(maker):
    session = MagicMock(commit=AsyncMock())
    error = await refuse_last_platform_admin(session, LastPlatformAdminError())
    assert error.status_code == 409 and error.detail["code"] == LAST_PLATFORM_ADMIN_CODE
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("route", "method"),
    [
        (lambda svc, uid: deactivate_user(uid, svc), "deactivate_user"),
        (lambda svc, uid: delete_user(uid, False, None, svc), "delete_user"),
    ],
)
async def test_the_user_routes_answer_409_and_commit_the_refusal(route, method):
    """Deactivation and deletion by id: the 409 with the stable code, not a 500, and the denied audit row kept."""
    svc = MagicMock(session=MagicMock(commit=AsyncMock()))
    setattr(svc, method, AsyncMock(side_effect=LastPlatformAdminError()))
    with pytest.raises(HTTPException) as caught:
        await route(svc, uuid.uuid4())
    assert caught.value.status_code == 409 and caught.value.detail["code"] == LAST_PLATFORM_ADMIN_CODE
    svc.session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_retry_is_a_503_with_retry_after_and_its_own_code():
    session = MagicMock(commit=AsyncMock())
    error = await refuse_last_platform_admin(session, LastPlatformAdminRetry())
    assert error.status_code == 503 and error.detail["code"] == LAST_PLATFORM_ADMIN_RETRY_CODE
    assert int(error.headers["Retry-After"]) >= 1
    session.commit.assert_awaited_once()  # the failure audit row is kept; nothing else was applied


@pytest.mark.asyncio
async def test_a_retry_is_audited_as_a_failure_not_as_denied(maker):
    (admin,) = await _seed(maker, 1)
    async with maker() as session:
        svc = _wire(_service(session))
        with patch(
            "autobot_shared.user_management.user_service_lifecycle.ensure_not_last_platform_admin",
            AsyncMock(side_effect=LastPlatformAdminRetry()),
        ):
            with pytest.raises(LastPlatformAdminRetry):
                await svc.set_platform_admin(admin, False)
    action = IdentityAuditAction.PLATFORM_ADMIN_CHANGED
    assert svc._audits == [(action, admin, {"attempt": "demote", "reason": LAST_PLATFORM_ADMIN_RETRY_CODE}, "failure")]


@pytest.mark.asyncio
async def test_a_concurrent_promotion_is_guarded_before_the_target_is_locked_on_its_own(maker):
    """The first read saw a non-admin; the row is an admin by the time of the lock. The admin rows (guard) come
    first, the target-only lock never: otherwise this is the target-first order that deadlocks."""
    (admin,) = await _seed(maker, 1, others=0)
    async with maker() as session:
        svc = _wire(_service(session))
        stale = await session.get(_User, admin)
        session.expunge(stale)
        stale.is_platform_admin = False  # what the first read saw
        order: list[str] = []
        real_guard, real_refresh = svc._guard_demotion, session.refresh

        async def get_stale(user_id, include_deleted=False):
            return stale

        async def guard(user_id):
            order.append("guard")
            return await real_guard(user_id)

        async def refresh(*args, **kwargs):
            order.append("target_lock")
            return await real_refresh(*args, **kwargs)

        svc.get_user, svc._guard_demotion, session.refresh = get_stale, guard, refresh
        with pytest.raises(LastPlatformAdminError):
            await svc.set_platform_admin(admin, False)
    assert order == ["guard"]  # the only admin is refused before the target was ever locked alone


@pytest.mark.asyncio
async def test_an_admin_row_the_session_already_loaded_is_refreshed_from_the_locked_row(maker):
    """Another admin demoted and committed after this session loaded it: the guard must judge the committed row."""
    target, other = await _seed(maker, 2)
    async with maker() as session, maker() as rival:
        assert (await session.get(_User, other)).is_platform_admin is True  # now in the identity map
        assert (await session.get(_User, target)).is_platform_admin is True
        await rival.execute(update(_User).where(_User.id == other).values(is_platform_admin=False))
        await rival.commit()
        with pytest.raises(LastPlatformAdminError):
            await ensure_not_last_platform_admin(session, _User, target)


@pytest.mark.asyncio
async def test_an_approval_decision_and_a_demotion_interleaved_both_complete_without_a_deadlock(maker):
    """Smoke test: both callers complete when interleaved under the harness's queueing lock (#21331).

    SQLite has no row locks and cannot deadlock, so this proves the callers compose, not the lock order. The
    evidence for the order is ``test_the_approval_check_issues_the_guards_id_ordered_set_lock``, which asserts the
    PostgreSQL-compiled statement is ``FOR UPDATE`` with ``ORDER BY users.id``, the same statement the guard issues.
    """
    first, second = await _seed(maker, 2)

    async def approval_decision() -> set[uuid.UUID]:
        async with maker() as session:
            eligible = await lock_active_platform_admin_ids(session, _User)
            await asyncio.sleep(0.05)  # the window in which a demotion would take rows in another order
            await session.commit()
            return eligible

    async def demotion() -> None:
        async with maker() as session:
            await ensure_not_last_platform_admin(session, _User, first)
            await session.execute(update(_User).where(_User.id == first).values(is_platform_admin=False))
            await session.commit()

    eligible, _ = await asyncio.wait_for(asyncio.gather(approval_decision(), demotion()), timeout=5)
    assert eligible in ({first, second}, {second})


def test_the_approval_check_issues_the_guards_id_ordered_set_lock():
    captured = []

    async def run(statement):
        captured.append(statement)
        return MagicMock(scalars=lambda: MagicMock(all=lambda: []))

    asyncio.run(lock_active_platform_admin_ids(MagicMock(execute=run), _User))
    sql = str(captured[0].compile(dialect=postgresql.dialect()))
    assert "FOR UPDATE" in sql and "ORDER BY users.id" in sql and "users.id = " not in sql
