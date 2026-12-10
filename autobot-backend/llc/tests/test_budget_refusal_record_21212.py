# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A budget-refused dispatch leaves one visible, de-duplicated activity record (#21212)."""

from __future__ import annotations

import asyncio
import uuid
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from llc.models.enums import ActivityEventType
from llc.scheduler.dispatch_gate import (
    BUDGET_EXHAUSTED,
    BUDGET_REFUSAL_CLAIM_TTL_SECONDS,
    BUDGET_REFUSAL_DEDUP_TTL_SECONDS,
    note_refused_wake,
    record_budget_refusal,
)

_GATE = "llc.scheduler.dispatch_gate"
_COMPANY = str(uuid.uuid4())
_NODE = uuid.uuid4()
_SLUG = "ceo-acme"


class _Redis:
    def __init__(self) -> None:
        self.data: dict = {}
        self.ttl: dict = {}

    async def get(self, key):
        return self.data.get(key)

    async def set(self, key, value, ex=None, nx=False):
        if nx and key in self.data:
            return None
        self.data[key] = value
        self.ttl[key] = ex
        return True

    async def exists(self, key):
        return int(key in self.data)

    async def delete(self, key):
        self.data.pop(key, None)
        self.ttl.pop(key, None)


class _Savepoint:
    """``session.begin_nested()``: records whether the savepoint was rolled back by an exception."""

    def __init__(self, env) -> None:
        self.env = env

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        self.env.savepoint_failed = exc_type is not None
        return False


class _Env:
    def __init__(self) -> None:
        self.redis = _Redis()
        self.remaining = Decimal("-1")
        self.audit = AsyncMock()
        self.session = MagicMock()
        self.session.commit = AsyncMock()
        self.session.rollback = AsyncMock()
        self.savepoint_failed = False
        self.session.begin_nested = MagicMock(return_value=_Savepoint(self))
        result = MagicMock()
        result.all.return_value = [(_NODE, _SLUG)]
        self.session.execute = AsyncMock(return_value=result)
        budget = MagicMock()
        budget.return_value.check_budget = AsyncMock(side_effect=lambda *a: (self.remaining, True, True))
        self.patches = [
            patch(f"{_GATE}.get_async_redis_client", AsyncMock(return_value=self.redis)),
            patch(f"{_GATE}.get_budget_service", budget),
            patch(f"{_GATE}.audit", self.audit),
        ]

    def __enter__(self):
        for p in self.patches:
            p.start()
        return self

    def __exit__(self, *exc):
        for p in self.patches:
            p.stop()

    async def refuse(self, reason=BUDGET_EXHAUSTED, ref=_SLUG) -> bool:
        return await record_budget_refusal(self.session, _COMPANY, ref, reason)


@pytest.mark.asyncio
async def test_a_budget_refusal_writes_one_company_scoped_record_naming_the_agent():
    with _Env() as env:
        assert await env.refuse() is True
    kwargs = env.audit.await_args.kwargs
    assert kwargs["event_type"] == ActivityEventType.BUDGET_DISPATCH_REFUSED
    assert kwargs["company_id"] == _COMPANY and kwargs["entity_id"] == str(_NODE)
    assert kwargs["metadata"] == {"agent_id": _SLUG, "reason": BUDGET_EXHAUSTED}
    env.session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_repeated_wakes_do_not_duplicate_the_record():
    with _Env() as env:
        results = [await env.refuse() for _ in range(3)]
    assert results == [True, False, False]
    assert env.audit.await_count == 1


@pytest.mark.asyncio
async def test_a_budget_change_then_another_refusal_writes_again():
    with _Env() as env:
        await env.refuse()
        env.remaining = Decimal("-7")  # limit raised, spent past it again
        assert await env.refuse() is True
        assert await env.refuse() is False
    assert env.audit.await_count == 2


@pytest.mark.asyncio
async def test_a_node_pk_reference_resolves_to_the_same_agent_and_episode():
    with _Env() as env:
        await env.refuse(ref=_SLUG)
        assert await env.refuse(ref=str(_NODE)) is False
    assert env.audit.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reason",
    [
        "agent status is paused",
        "agent is paused",
        "company is paused",
        "pause state is unreadable",
        "dispatch state could not be read",
        "agent has no company, so its budget cannot be read",
        "assigned agent was not found in this company",
    ],
)
async def test_other_refusal_reasons_stay_log_only(reason):
    with _Env() as env:
        assert await env.refuse(reason=reason) is False
    env.audit.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_failed_write_sets_no_mark_rolls_back_only_its_savepoint_and_is_retried():
    with _Env() as env:
        env.audit.side_effect = [RuntimeError("db down"), None]
        assert await env.refuse() is False
        assert env.redis.data == {}  # claim released, so the retry is not deduplicated away
        assert env.savepoint_failed is True  # the savepoint undid the write
        env.session.rollback.assert_not_awaited()  # the caller's own pending work is untouched
        assert await env.refuse() is True
    assert env.audit.await_count == 2
    assert len(env.redis.data) == 1


@pytest.mark.asyncio
async def test_a_failure_after_the_write_but_before_the_mark_leaves_no_mark_and_the_next_wake_records():
    with _Env() as env:
        env.session.commit.side_effect = [RuntimeError("connection lost at commit"), None]
        assert await env.refuse() is False
        assert env.redis.data == {}  # claim released
        env.session.rollback.assert_awaited_once()  # a failed commit leaves the transaction unusable
        assert await env.refuse() is True
    assert env.audit.await_count == 2


@pytest.mark.asyncio
async def test_the_mark_is_set_only_after_the_commit():
    with _Env() as env:
        seen: list = []
        env.session.commit.side_effect = lambda: seen.append(dict(env.redis.data))
        assert await env.refuse() is True
    assert [list(v.values()) for v in seen] == [["claimed"]]  # only the short claim exists at commit time
    assert list(env.redis.data.values()) == ["1"]


@pytest.mark.asyncio
async def test_a_failure_before_any_write_leaves_the_callers_session_untouched():
    with _Env() as env:
        env.redis.set = AsyncMock(side_effect=ConnectionError("redis read error"))
        env.session.execute = AsyncMock(side_effect=RuntimeError("node lookup failed"))
        assert await env.refuse() is False
    env.session.rollback.assert_not_awaited()
    env.session.begin_nested.assert_not_called()
    env.audit.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_budget_read_failure_before_any_write_does_not_roll_back_the_caller():
    with _Env() as env:
        failing = MagicMock(return_value=MagicMock(check_budget=AsyncMock(side_effect=RuntimeError("no budget row"))))
        with patch(f"{_GATE}.get_budget_service", failing):
            assert await env.refuse() is False
    env.session.rollback.assert_not_awaited()
    env.audit.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("down", ["none", "raises"])
async def test_a_dedup_store_outage_still_writes_the_record(down):
    with _Env() as env:
        if down == "none":
            with patch(f"{_GATE}.get_async_redis_client", AsyncMock(return_value=None)):
                assert await env.refuse() is True
        else:
            env.redis.set = AsyncMock(side_effect=ConnectionError("redis down"))
            assert await env.refuse() is True
    env.audit.assert_awaited_once()


@pytest.mark.asyncio
async def test_the_scheduler_hook_logs_and_records():
    with _Env() as env:
        await note_refused_wake(env.session, _COMPANY, _SLUG, BUDGET_EXHAUSTED)
    env.audit.assert_awaited_once()


@pytest.mark.asyncio
async def test_concurrent_wakes_write_exactly_one_row_and_exactly_one_wins():
    with _Env() as env:

        async def slow_audit(*a, **k):
            await asyncio.sleep(0)  # yield mid-write so the other wake interleaves

        env.audit.side_effect = slow_audit
        results = await asyncio.gather(env.refuse(), env.refuse())
    assert sorted(results) == [False, True]
    assert env.audit.await_count == 1


@pytest.mark.asyncio
async def test_a_failed_write_releases_the_claim_so_the_next_call_records():
    with _Env() as env:
        env.audit.side_effect = [RuntimeError("db down"), None]
        assert await env.refuse() is False
        assert env.redis.data == {}
        assert await env.refuse() is True
    assert env.audit.await_count == 2


@pytest.mark.asyncio
async def test_a_successful_write_leaves_the_key_with_the_full_ttl():
    with _Env() as env:
        assert await env.refuse() is True
    (key,) = env.redis.data
    assert env.redis.ttl[key] == BUDGET_REFUSAL_DEDUP_TTL_SECONDS
    assert BUDGET_REFUSAL_CLAIM_TTL_SECONDS < BUDGET_REFUSAL_DEDUP_TTL_SECONDS
