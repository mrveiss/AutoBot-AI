# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Abstract pricing source interface and data model (GH#6480).

Adding a new provider:
1. Create a subclass of PricingSource in a new `<provider>_source.py` file.
2. Implement `async def fetch(self) -> dict[str, ModelPricing]`.
3. Return it from `services/pricing_refresh.py:_build_sources`.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timezone

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


def _optional_float(value: object) -> float | None:
    """A stored price, or None when the source never stated one."""
    return None if value is None else float(value)  # type: ignore[arg-type]


@dataclass
class ModelPricing:
    """Pricing for a single model, all values in USD per 1 million tokens.

    A cache price the source does not state is None -- unknown, never free (#16229).
    """

    provider: str
    model_id: str
    input_per_1m: float
    output_per_1m: float
    cache_read_per_1m: float | None = None
    cache_write_per_1m: float | None = None
    updated_at: datetime | None = None
    #: Catalogue the price came from: "litellm", "openrouter", or "" for a legacy baseline (#16229).
    source: str = ""
    #: Cross-check verdict: "agree", "disagree", "single" (one catalogue only), "unchecked", or "".
    crosscheck: str = ""
    #: Audio tokens of a realtime model, priced apart from text (#16326); None is unknown, never the text rate.
    audio_input_per_1m: float | None = None
    audio_output_per_1m: float | None = None
    audio_cache_read_per_1m: float | None = None

    def to_dict(self) -> dict:
        return {
            "provider": self.provider,
            "model_id": self.model_id,
            "input_per_1m": self.input_per_1m,
            "output_per_1m": self.output_per_1m,
            "cache_read_per_1m": self.cache_read_per_1m,
            "cache_write_per_1m": self.cache_write_per_1m,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
            "source": self.source,
            "crosscheck": self.crosscheck,
            "audio_input_per_1m": self.audio_input_per_1m,
            "audio_output_per_1m": self.audio_output_per_1m,
            "audio_cache_read_per_1m": self.audio_cache_read_per_1m,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "ModelPricing":
        updated_at = None
        if data.get("updated_at"):
            try:
                updated_at = datetime.fromisoformat(data["updated_at"])
            except ValueError:
                pass
        return cls(
            provider=data["provider"],
            model_id=data["model_id"],
            input_per_1m=float(data["input_per_1m"]),
            output_per_1m=float(data["output_per_1m"]),
            cache_read_per_1m=_optional_float(data.get("cache_read_per_1m")),
            cache_write_per_1m=_optional_float(data.get("cache_write_per_1m")),
            updated_at=updated_at,
            source=str(data.get("source") or ""),
            crosscheck=str(data.get("crosscheck") or ""),
            audio_input_per_1m=_optional_float(data.get("audio_input_per_1m")),
            audio_output_per_1m=_optional_float(data.get("audio_output_per_1m")),
            audio_cache_read_per_1m=_optional_float(data.get("audio_cache_read_per_1m")),
        )

    def as_legacy_dict(self) -> dict[str, float]:
        """Return the format used by MODEL_PRICING_PER_1M_TOKENS."""
        return {"input": self.input_per_1m, "output": self.output_per_1m}


class PricingSource(ABC):
    """Abstract base for provider pricing fetchers."""

    provider: str

    @abstractmethod
    async def fetch(self) -> dict[str, ModelPricing]:
        """Fetch current pricing for all known models.

        Returns a mapping of model_id → ModelPricing. Never raises; return
        an empty dict on failure and log the error in the implementation.
        """

    def _now(self) -> datetime:
        return datetime.now(tz=timezone.utc)


class BaselinePricingSource(PricingSource):
    """Base for providers with no live pricing API — returns a hardcoded baseline.

    Concrete subclasses set two class attributes:
        _PROVIDER: str — provider name (also assigned to `provider`).
        _BASELINE: list of (model_id, input_per_1m, output_per_1m[, cache_read_per_1m])
                   tuples. The optional 4th element defaults to 0.0 when omitted.
    """

    _PROVIDER: str = ""
    _BASELINE: list[tuple] = []

    async def fetch(self) -> dict[str, ModelPricing]:
        result: dict[str, ModelPricing] = {}
        for entry in self._BASELINE:
            model_id, inp, out = entry[0], entry[1], entry[2]
            cache_read = entry[3] if len(entry) > 3 else 0.0
            result[model_id] = ModelPricing(
                provider=self._PROVIDER,
                model_id=model_id,
                input_per_1m=inp,
                output_per_1m=out,
                cache_read_per_1m=cache_read,
                # #16230/#16233: NOT `self._now()`. These are literals in a
                # source file; stamping them with the moment they were read
                # made a price frozen years ago report as fetched seconds ago,
                # and `/cost/pricing` published that as the catalogue's real
                # freshness. `None` is what `ModelPricing` already means by
                # "the source does not state this" -- unknown, never today.
                # A per-file as-of date would be better than `None`, but none
                # of the five files records when its literals were last
                # verified, and inventing one would put the same wrong answer
                # back in a more credible shape.
                updated_at=None,
                # Provenance travels with the price, so a consumer never has to
                # infer where it came from: nothing else writes "baseline", and
                # "stale" says this price was never cross-checked against a
                # second live catalogue because there was not one to check.
                source="baseline",
                crosscheck="stale",
            )
        logger.debug("%s.fetch returned %d models", type(self).__name__, len(result))
        return result
