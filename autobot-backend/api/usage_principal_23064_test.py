# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An admin recording usage for another user charges that user's organisation, not the admin's (#23064)."""

from unittest.mock import AsyncMock, MagicMock

import pytest

import services.budget_policy as bp_mod
import services.chat_budget_gate as gate
import services.llm_cost_tracker as tracker_mod
from api import usage, usage_principal
from api.schemas_analytics import UsageRecordEndpointRequest
from autobot_shared.time_utils import parse_utc_iso
from services.chat_budget_gate_entries_test import ORG, USER, _tracker, redis  # noqa: F401 -- fixture

OTHER_ORG, OTHER_ID = "org-b", "22222222-2222-4222-8222-222222222222"
FIXED_STAMP = "2026-03-04T05:06:07+00:00"  # the record's own time: every key below reads this, never the clock
ADMIN = {"user_id": USER, "username": USER, "org_id": ORG, "role": "admin"}


async def _record(redis, monkeypatch, user, named):  # noqa: F811
    monkeypatch.setattr(tracker_mod, "utc_timestamp", lambda: FIXED_STAMP)
    monkeypatch.setattr(usage, "get_cost_tracker", lambda: _tracker(redis))
    monkeypatch.setattr(usage, "named_user_principal", named)
    body = UsageRecordEndpointRequest(
        provider="p", model="m", input_tokens=1_000_000, output_tokens=0, user_id=OTHER_ID
    )
    return await usage.record_usage_event(body, current_user=user)


@pytest.mark.asyncio
async def test_an_admin_recording_for_a_user_of_another_organisation_charges_that_organisation(
    redis, monkeypatch  # noqa: F811
):
    """AC1, two organisations: the named user's organisation gets the hourly and daily totals; the admin's none."""
    result = await _record(redis, monkeypatch, ADMIN, AsyncMock(return_value=(OTHER_ID, OTHER_ORG)))

    cost = result["cost_usd"]
    assert cost > 0
    when = parse_utc_iso(FIXED_STAMP)
    assert float(await redis.get(bp_mod.hourly_spend_key(gate.TENANT_SPEND_NS, OTHER_ORG, when))) == cost
    day = when.strftime("%Y-%m-%d")
    assert float(await redis.get(f"{gate.TENANT_SPEND_NS}:{OTHER_ORG}:daily:{day}")) == cost
    assert await redis.get(bp_mod.hourly_spend_key(gate.TENANT_SPEND_NS, ORG, when)) is None
    assert await redis.get(f"{gate.TENANT_SPEND_NS}:{ORG}:daily:{day}") is None
    assert float(await redis.get(bp_mod.hourly_spend_key(gate.USER_SPEND_NS, OTHER_ID, when))) == cost


@pytest.mark.asyncio
async def test_a_named_user_with_no_organisation_charges_no_organisation(redis, monkeypatch):  # noqa: F811
    await _record(redis, monkeypatch, ADMIN, AsyncMock(return_value=(OTHER_ID, "")))
    assert await redis.get(bp_mod.hourly_spend_key(gate.TENANT_SPEND_NS, ORG, parse_utc_iso(FIXED_STAMP))) is None


@pytest.mark.asyncio
async def test_the_named_user_is_found_by_id_or_username_and_an_unknown_one_has_no_organisation(monkeypatch):
    org_id = "33333333-3333-4333-8333-333333333333"
    session = MagicMock()
    session.execute = AsyncMock(return_value=MagicMock(first=lambda: MagicMock(id=OTHER_ID, org_id=org_id)))
    factory = MagicMock(
        return_value=MagicMock(__aenter__=AsyncMock(return_value=session), __aexit__=AsyncMock(return_value=False))
    )
    monkeypatch.setattr(usage_principal, "get_async_session_factory", lambda: factory)

    assert await usage_principal.named_user_principal(OTHER_ID) == (OTHER_ID, org_id)
    assert await usage_principal.named_user_principal("bob") == (OTHER_ID, org_id)

    session.execute = AsyncMock(return_value=MagicMock(first=lambda: None))
    assert await usage_principal.named_user_principal("ghost") == ("ghost", "")
    session.execute = AsyncMock(side_effect=RuntimeError("down"))
    assert await usage_principal.named_user_principal("bob") == ("bob", ""), "an unreadable table never raises"


@pytest.mark.asyncio
async def test_a_uuid_shaped_username_is_tried_as_a_username_after_the_id_lookup_finds_no_one(monkeypatch):
    """The username validator permits 32 hex characters, which also parse as a UUID: the id miss falls to the name."""
    org_id, uuid_like = "33333333-3333-4333-8333-333333333333", "0123456789abcdef0123456789abcdef"
    miss, hit = MagicMock(first=lambda: None), MagicMock(first=lambda: MagicMock(id=OTHER_ID, org_id=org_id))
    session = MagicMock(execute=AsyncMock(side_effect=[miss, hit]))
    factory = MagicMock(
        return_value=MagicMock(__aenter__=AsyncMock(return_value=session), __aexit__=AsyncMock(return_value=False))
    )
    monkeypatch.setattr(usage_principal, "get_async_session_factory", lambda: factory)

    assert await usage_principal.named_user_principal(uuid_like) == (OTHER_ID, org_id)
    assert session.execute.await_count == 2  # the id first, then the username

    session.execute = AsyncMock(side_effect=[hit])
    assert await usage_principal.named_user_principal(OTHER_ID) == (OTHER_ID, org_id)
    assert session.execute.await_count == 1  # an id that matches wins without a second lookup
