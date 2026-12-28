# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The budget-refusal dedup is atomic in the database: one row per episode, no loss window (#22521)."""

import asyncio
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from llc.models.budget_refusal_mark import LLCBudgetRefusalMark as Mark
from llc.scheduler import dispatch_gate
from llc.services.budget_refusal_mark import claim_refusal_episode

_COMPANY, _NODE, _TTL = uuid.uuid4(), uuid.uuid4(), 86400


@pytest.fixture
async def factory(tmp_path):
    engine = create_async_engine(  # canonical: ignore py-adhoc-db-engine (test-local engine)
        f"sqlite+aiosqlite:///{tmp_path / 'marks.db'}"
    )
    async with engine.begin() as conn:
        await conn.run_sync(Mark.__table__.create)
    yield async_sessionmaker(  # canonical: ignore py-adhoc-db-engine (test-local factory)
        engine, expire_on_commit=False
    )
    await engine.dispose()


async def _claim(factory, remaining="-1", now=None) -> bool:
    async with factory() as session:
        won = await claim_refusal_episode(session, _COMPANY, _NODE, remaining, _TTL, now=now)
        await session.commit()
    return won


@pytest.mark.asyncio
async def test_two_concurrent_sessions_for_one_episode_produce_exactly_one_winner(factory):
    outcomes = await asyncio.gather(_claim(factory), _claim(factory))
    assert sorted(outcomes) == [False, True]
    async with factory() as session:
        assert len((await session.execute(select(Mark))).scalars().all()) == 1


@pytest.mark.asyncio
async def test_a_changed_remaining_amount_is_a_new_episode(factory):
    assert await _claim(factory, "-1") is True
    assert await _claim(factory, "-2") is True


@pytest.mark.asyncio
async def test_an_episode_is_restated_only_once_a_full_ttl_has_passed(factory):
    start = _TTL - 1  # one second before a multiple of the TTL: no clock boundary may reopen the episode
    assert await _claim(factory, now=start) is True
    assert await _claim(factory, now=start + 2) is False
    assert await _claim(factory, now=start + _TTL) is True
    assert await _claim(factory, now=start + _TTL + 1) is False


class _Savepoint:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def _session() -> MagicMock:
    session = MagicMock()
    session.begin_nested = MagicMock(return_value=_Savepoint())
    session.commit = AsyncMock()
    return session


@pytest.mark.asyncio
async def test_a_lost_mark_writes_no_activity_row_and_commits_nothing():
    session, audit = _session(), AsyncMock()
    with (
        patch.object(dispatch_gate, "claim_refusal_episode", AsyncMock(return_value=False)),
        patch.object(dispatch_gate, "audit", audit),
    ):
        assert await dispatch_gate._write_refusal(session, _COMPANY, _NODE, "slug", "-1") is False
    audit.assert_not_awaited()
    session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_mark_and_the_row_are_written_in_one_savepoint_and_a_crash_in_between_keeps_neither():
    """The mark is claimed inside ``begin_nested`` before the row; a failing row append propagates out of the
    savepoint, so SQLAlchemy rolls the mark back with it and the next wake records."""
    order, session = [], _session()
    session.begin_nested = MagicMock(side_effect=lambda: order.append("savepoint") or _Savepoint())

    async def _mark(*_args):
        order.append("mark")
        return True

    async def _boom(*_args, **_kwargs):
        order.append("audit")
        raise RuntimeError("crash between the mark and the row")

    with (
        patch.object(dispatch_gate, "claim_refusal_episode", _mark),
        patch.object(dispatch_gate, "audit", _boom),
        pytest.raises(RuntimeError),
    ):
        await dispatch_gate._write_refusal(session, _COMPANY, _NODE, "slug", "-1")
    assert order == ["savepoint", "mark", "audit"]
    session.commit.assert_not_awaited()
