# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a realtime voice session cost (#7421, #16326).

The provider bills text, audio and cached input apart, so each kind of token is priced at its own rate from the
pricing store (#16229). When any of them cannot be priced, the cost is unknown: never $0, and never audio at
the text rate. The one stand-in: cached audio with no rate of its own is priced at the full audio input rate,
which is never too low.

A session is priced for its whole length at the price that admitted it, kept on its record: the list being
unreadable later changes nothing.
"""

from __future__ import annotations

from typing import Any

from autobot_shared.logging_manager import get_logger
from llm_shared.pricing.sources import ModelPricing
from llm_shared.pricing.sync_cache import PricingCacheCold, get_cached_price

logger = get_logger(__name__)

_TOKENS_PER_MILLION = 1_000_000


def estimate_cost(record: Any) -> float | None:
    """USD for the session in *record*, or None when it cannot be worked out."""
    if _lacks_a_split(record):
        return None
    if not (record.input_tokens or record.output_tokens or record.cached_input_tokens):
        return 0.0
    price = ModelPricing.from_dict(record.price) if record.price else listed_price(record.model)
    return None if price is None else _priced(_billed(record, price))


def listed_price(model: str) -> ModelPricing | None:
    """The price of *model* in the list this process holds; None when it has none or the list is cold or stale."""
    try:
        return get_cached_price(model)
    except PricingCacheCold:
        return None


class PriceListUnavailable(Exception):
    """The price list is cold or stale and could not be read, so nothing is known about any price."""


async def _read_price_list(model: str) -> ModelPricing | None:
    """The price of *model* after one bounded read of the list, shared with whoever else is waiting."""
    from llm_shared.pricing.sync_cache_scheduler import refresh_snapshot_now  # needs 3.11, unlike a price read

    try:
        await refresh_snapshot_now()
        return get_cached_price(model)
    except Exception as exc:
        logger.warning("The price list could not be read: %s", type(exc).__name__)
        raise PriceListUnavailable() from exc


async def complete_price(model: str) -> ModelPricing | None:
    """The price a session on *model* can be costed at: text, cached-text and audio rates are all known.
    None when one of them is not.

    A cached-audio rate is not needed: without one, cached audio is priced at the full audio input rate.
    Raises PriceListUnavailable when the list cannot be read.
    """
    try:
        price = get_cached_price(model)
    except PricingCacheCold:  # cold or stale: read it now
        price = await _read_price_list(model)
    if price is None:
        return None
    needed = (price.cache_read_per_1m, price.audio_input_per_1m, price.audio_output_per_1m)
    return None if None in needed else price


def refresh_cost(record: Any) -> None:
    """Write the cost of the usage now on *record*; unknown while a reply in it was not measured."""
    record.estimated_cost_usd = None if record.unmeasured_replies else estimate_cost(record)


def _lacks_a_split(record: Any) -> bool:
    """Usage whose text and audio shares are not known: tokens sent without them, or audio seconds alone."""
    audio_tokens = record.audio_input_tokens or record.audio_output_tokens
    return bool(record.unsplit_tokens or ((record.audio_in_s or record.audio_out_s) and not audio_tokens))


def _billed(record: Any, price: ModelPricing) -> list[tuple[int, float | None]]:
    """(tokens, rate per 1M) for each kind the provider bills; its totals include the audio and cached ones."""
    cached_text = record.cached_input_tokens - record.cached_audio_tokens
    cached_audio_rate = price.audio_cache_read_per_1m
    if cached_audio_rate is None:
        cached_audio_rate = price.audio_input_per_1m  # the full rate: never too low
    return [
        (record.input_tokens - record.audio_input_tokens - cached_text, price.input_per_1m),
        (cached_text, price.cache_read_per_1m),
        (record.audio_input_tokens - record.cached_audio_tokens, price.audio_input_per_1m),
        (record.cached_audio_tokens, cached_audio_rate),
        (record.output_tokens - record.audio_output_tokens, price.output_per_1m),
        (record.audio_output_tokens, price.audio_output_per_1m),
    ]


def _priced(billed: list[tuple[int, float | None]]) -> float | None:
    """The total in USD; None when a count does not add up or a kind that was used has no rate."""
    if any(tokens < 0 or (tokens and rate is None) for tokens, rate in billed):
        return None
    return sum(tokens * rate for tokens, rate in billed if tokens) / _TOKENS_PER_MILLION
