# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Checks a setting passes before anything reads it (#19730).

A duration is positive and finite, or the field's default is used.

``TimeoutConfig`` inherits ``PositiveSecondsSettings``, so every ``config.timeout.<name>`` in seconds is checked once,
where it is read from the environment. Its readers hand the value to ``aiohttp.ClientTimeout`` (zero switches the
deadline off), to ``asyncio.wait_for`` (zero expires at once) and to ``int()`` (``nan`` and ``inf`` raise).

An unusable value logs a warning and the default is used, the same posture as ``ssot_llm_sampling``.

A name its readers compare with lowercase literals is a ``LowerCase``.
"""

from __future__ import annotations

import logging
import math
from typing import Annotated, Any

from pydantic import BeforeValidator, field_validator
from pydantic_settings import BaseSettings

# stdlib logger: this is a leaf under ssot_config, and get_logger reads config (an import cycle, #23026)
logger = logging.getLogger(__name__)

LowerCase = Annotated[str, BeforeValidator(lambda value: str(value).strip().lower())]


class PositiveSecondsSettings(BaseSettings):
    """Base of a settings model whose float fields are durations in seconds."""

    @field_validator("*", mode="after")
    @classmethod
    def _positive_and_finite(cls, value: Any, info: Any) -> Any:
        """Replace a zero, negative or non-finite float; the int fields (milliseconds, counts, TTLs) pass through."""
        if not isinstance(value, float) or (math.isfinite(value) and value > 0):
            return value
        field = cls.model_fields[info.field_name]
        logger.warning(
            "%s=%r is not a positive, finite number of seconds; using the default %s",
            field.alias or info.field_name,
            value,
            field.default,
        )
        return field.default
