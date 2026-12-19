# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Chat sampling settings: the one env-backed home of ``temperature`` and ``top_p`` (#23428).

``AUTOBOT_LLM_TEMPERATURE`` and ``AUTOBOT_LLM_TOP_P`` are the settings. ``LLM_TEMPERATURE`` / ``LLM_TOP_P`` are
deprecated aliases (the names ``llm_shared.models.LLMSettings`` used to read on its own); when both spellings are set
the ``AUTOBOT_*`` one wins, because ``AliasChoices`` takes the first name that is present.

An unparseable or non-finite value ("abc", "nan") never fails the config load: it logs a warning and the default is
used, the same posture as the sibling lenient settings (``ssot_tracing_settings``).

This is a leaf module: it imports nothing from ``ssot_config`` / ``ssot_constants``, so ``ssot_config`` can inherit it
without a cycle. The defaults live here and ``ssot_constants.ModelConfig.DEFAULT_TEMPERATURE`` / ``DEFAULT_TOP_P``
re-export them, so ``ModelConfig`` stays the name the rest of the code reads.
"""

from __future__ import annotations

import logging
import math
import os
from typing import Any

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once
from autobot_shared.paths import project_root

logger = get_logger(__name__)

DEFAULT_TEMPERATURE: float = 0.7
DEFAULT_TOP_P: float = 0.9

# String literals in the ``AliasChoices`` below, so the env-alias census (#17419) reads them.
TEMPERATURE_ENV = "AUTOBOT_LLM_TEMPERATURE"
TEMPERATURE_LEGACY_ENV = "LLM_TEMPERATURE"
TOP_P_ENV = "AUTOBOT_LLM_TOP_P"
TOP_P_LEGACY_ENV = "LLM_TOP_P"

_LEGACY_OF = {TEMPERATURE_ENV: TEMPERATURE_LEGACY_ENV, TOP_P_ENV: TOP_P_LEGACY_ENV}


def warn_if_legacy_only(canonical: str) -> None:
    """Log once when only the deprecated spelling of *canonical* is set in the process environment."""
    legacy = _LEGACY_OF[canonical]
    if legacy in os.environ and canonical not in os.environ:
        log_once(
            logger,
            logging.WARNING,
            f"deprecated-env:{legacy}",
            "%s is deprecated; set %s instead (the %s value is still honoured)",
            legacy,
            canonical,
            legacy,
        )


def coerce_sampling(value: Any, default: float, name: str) -> float:
    """*value* as a finite float; empty, unparseable or non-finite falls back to *default* with a warning."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = math.nan
    if not math.isfinite(number):
        logger.warning("Ignoring invalid %s value %r; using the default %s", name, value, default)
        return default
    return number


class LlmSamplingSettings(BaseSettings):
    """``config.misc.llm_temperature`` / ``llm_top_p``; read as ``config.llm_temperature`` / ``config.llm_top_p``."""

    model_config = SettingsConfigDict(env_file=str(project_root() / ".env"), env_file_encoding="utf-8", extra="ignore")

    llm_temperature: float = Field(
        default=DEFAULT_TEMPERATURE, validation_alias=AliasChoices("AUTOBOT_LLM_TEMPERATURE", "LLM_TEMPERATURE")
    )
    llm_top_p: float = Field(default=DEFAULT_TOP_P, validation_alias=AliasChoices("AUTOBOT_LLM_TOP_P", "LLM_TOP_P"))

    @field_validator("llm_temperature", "llm_top_p", mode="before")
    @classmethod
    def _lenient(cls, value: Any, info: Any) -> float:
        canonical = TEMPERATURE_ENV if info.field_name == "llm_temperature" else TOP_P_ENV
        warn_if_legacy_only(canonical)
        return coerce_sampling(value, cls.model_fields[info.field_name].default, canonical)
