# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#22618: a price a row does not state is unknown (None), never free (0.0)."""

import pytest

from api.schemas_pricing import PricingOverrideRequest
from llm_shared.pricing.sources import BaselinePricingSource, ModelPricing


class _Rows(BaselinePricingSource):
    provider = _PROVIDER = "test"
    _BASELINE = [("three", 1.0, 2.0), ("four", 1.0, 2.0, 0.1)]


@pytest.mark.asyncio
async def test_a_three_tuple_row_has_no_cache_read_price():
    rows = await _Rows().fetch()

    assert rows["three"].cache_read_per_1m is None
    assert rows["four"].cache_read_per_1m == 0.1


@pytest.mark.asyncio
async def test_the_unknown_price_survives_the_stored_form():
    stored = (await _Rows().fetch())["three"].to_dict()

    assert stored["cache_read_per_1m"] is None
    assert ModelPricing.from_dict(stored).cache_read_per_1m is None


def test_an_override_without_cache_prices_leaves_them_unknown():
    body = PricingOverrideRequest(input_per_1m=1.0, output_per_1m=2.0)
    cleared = PricingOverrideRequest(input_per_1m=1.0, output_per_1m=2.0, cache_read_per_1m=None)

    assert (body.cache_read_per_1m, body.cache_write_per_1m, cleared.cache_read_per_1m) == (None, None, None)
