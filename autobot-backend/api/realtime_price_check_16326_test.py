# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A realtime call is opened only for a model whose price is known (#16326)."""

from __future__ import annotations

import asyncio
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.realtime_session import router
from api.user_management.dependencies import get_current_user
from llm_shared.pricing import sync_cache
from llm_shared.pricing.sources import ModelPricing
from services.voice_realtime_cost import PriceListUnavailable, complete_price
from tests.helpers._voice_realtime_fakes import calls_over_fake_redis, priced_realtime_model

_MODEL = "gpt-realtime-2"
_PRICE = ModelPricing(
    provider="openai",
    model_id=_MODEL,
    input_per_1m=4.0,
    output_per_1m=16.0,
    cache_read_per_1m=0.4,
    audio_input_per_1m=32.0,
    audio_output_per_1m=64.0,
)


@pytest.fixture
def price_list(monkeypatch):
    """A cold price list in this process, and the read that would fill it."""
    sync_cache._reset_for_tests()
    calls_over_fake_redis(monkeypatch)
    read = AsyncMock(return_value={_MODEL: _PRICE})
    monkeypatch.setattr("llm_shared.pricing.redis_store.PricingRedisStore.get_all_by_model", read)
    monkeypatch.setattr("api.realtime_session._get_model", lambda: _MODEL)
    yield read
    sync_cache._reset_for_tests()


def _post(provider_field: str = "openai", **extra_fields: str):
    negotiation = MagicMock(answer=b"v=0", media_type="application/sdp", headers={}, call_id="rtc_1")
    provider = MagicMock(provider_id="openai", negotiate=AsyncMock(return_value=negotiation))
    app = FastAPI()
    app.include_router(router, prefix="/api/voice/realtime")
    app.dependency_overrides[get_current_user] = lambda: {"user_id": "alice", "role": "user"}
    with (
        patch("api.realtime_session.get_active_realtime_provider", return_value=provider),
        patch("api.realtime_session._session_tools", AsyncMock(return_value=[])),
        patch("api.realtime_session._start_telemetry", AsyncMock()),
    ):
        data = {"sdp": "v=0", "provider": provider_field, **extra_fields}
        response = TestClient(app).post("/api/voice/realtime/session", data=data)
    return response, provider


def test_a_cold_list_is_read_and_the_call_goes_on(price_list):
    response, provider = _post()

    assert response.status_code == 200
    price_list.assert_awaited_once()
    provider.negotiate.assert_awaited_once()


def test_the_price_that_admitted_the_call_is_kept_with_the_session(price_list, monkeypatch):
    started = AsyncMock()
    monkeypatch.setattr("api.realtime_session._start_telemetry", started)

    _post()

    assert started.await_args.args[2:] == (_MODEL, _PRICE)


def test_a_list_that_cannot_be_read_has_its_own_answer_and_nothing_is_sent(price_list):
    price_list.side_effect = ConnectionError("down")

    response, provider = _post()

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "price_list_unavailable"
    provider.negotiate.assert_not_called()


def test_a_list_that_was_read_without_the_price_is_price_unknown(price_list):
    price_list.return_value = {}

    response, provider = _post()

    assert response.status_code == 424
    assert response.json()["detail"]["code"] == "price_unknown"
    provider.negotiate.assert_not_called()


@pytest.mark.asyncio
async def test_a_stale_list_is_read_again(price_list):
    long_ago = time.monotonic() - sync_cache.MAX_SNAPSHOT_AGE_S - 1
    sync_cache._snapshot = sync_cache._Snapshot(prices={}, fetched_at=long_ago)

    assert await complete_price(_MODEL) == _PRICE
    price_list.assert_awaited_once()


@pytest.mark.asyncio
async def test_requests_that_arrive_together_share_one_read(price_list):
    assert await asyncio.gather(*[complete_price(_MODEL) for _ in range(3)]) == [_PRICE] * 3
    price_list.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_failed_read_is_not_an_unknown_price(price_list):
    price_list.side_effect = ConnectionError("down")

    with pytest.raises(PriceListUnavailable):
        await complete_price(_MODEL)


def test_an_empty_provider_in_the_form_opens_nothing(price_list):
    # `session` was once a required field: sent too, so only the empty provider can be what is refused
    response, provider = _post("", session="{}")

    assert response.status_code == 422
    assert [error["loc"] for error in response.json()["detail"]] == [["body", "provider"]]
    provider.negotiate.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["cache_read_per_1m", "audio_input_per_1m", "audio_output_per_1m"])
async def test_a_price_without_one_of_these_rates_is_not_complete(monkeypatch, missing):
    priced_realtime_model(monkeypatch, **{missing: None})

    assert await complete_price(_MODEL) is None


@pytest.mark.asyncio
async def test_a_price_without_a_cached_audio_rate_is_complete(monkeypatch):
    price = priced_realtime_model(monkeypatch, audio_cache_read_per_1m=None)

    assert await complete_price(_MODEL) == price
