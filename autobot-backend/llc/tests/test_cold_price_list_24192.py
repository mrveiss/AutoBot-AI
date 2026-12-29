# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A cost event that arrives before a worker has read the price list is charged, not refused (#24192)."""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import AsyncMock, patch

import pytest

from llc.exceptions import UnpricedModel
from llc.services.budget import BudgetService, _cost_when_priced
from llc.tests.test_budget_service import _make_row, _make_session
from llm_shared.pricing import sync_cache
from llm_shared.pricing.sources import ModelPricing

_MODEL = "priced-model"
_STORE = "llm_shared.pricing.redis_store.PricingRedisStore"


@pytest.fixture(autouse=True)
def _cold_cache():
    sync_cache._reset_for_tests()
    yield
    sync_cache._reset_for_tests()


def _store(read: AsyncMock):
    return patch(_STORE, return_value=type("Store", (), {"get_all_by_model": read}))


@pytest.mark.asyncio
async def test_the_price_list_is_read_for_the_event_that_needs_it():
    price = ModelPricing(provider="test", model_id=_MODEL, input_per_1m=3.0, output_per_1m=15.0)
    with _store(AsyncMock(return_value={_MODEL: price})):
        assert await _cost_when_priced(_MODEL, "agent-a", 1_000_000, 0) == Decimal("3")


@pytest.mark.asyncio
async def test_a_cost_event_on_a_cold_list_is_charged():
    """Through the call the routes use, so the read cannot be left out of it."""
    price = ModelPricing(provider="test", model_id=_MODEL, input_per_1m=3.0, output_per_1m=15.0)
    session = _make_session(_make_row(spent=0.5, limit=10.0))
    company = "00000000-0000-4000-8000-0000000000c1"
    with (
        _store(AsyncMock(return_value={_MODEL: price})),
        patch("llc.services.budget.get_async_redis_client", AsyncMock(return_value=None)),
    ):
        cost = await BudgetService().ingest_cost_event(session, "agent-001", company, 1_000_000, 0, _MODEL)
    assert cost == Decimal("3")


@pytest.mark.asyncio
async def test_a_store_that_cannot_be_reached_still_refuses():
    """No price is made up: with Redis down the event is refused, as before."""
    with _store(AsyncMock(side_effect=ConnectionError("down"))), pytest.raises(UnpricedModel):
        await _cost_when_priced(_MODEL, "agent-a", 10, 10)


@pytest.mark.asyncio
async def test_a_local_model_needs_no_price_list():
    read = AsyncMock(return_value={})
    with _store(read), patch("llc.services.budget.is_local_model", return_value=True):
        assert await _cost_when_priced("local", "agent-a", 10, 10) == Decimal("0")
    read.assert_not_awaited()
