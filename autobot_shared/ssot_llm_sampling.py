# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Chat sampling settings: the one env-backed home of ``temperature`` and ``top_p`` (#23428).

``AUTOBOT_LLM_TEMPERATURE`` and ``AUTOBOT_LLM_TOP_P`` are the settings. ``LLM_TEMPERATURE`` / ``LLM_TOP_P`` are
deprecated aliases (the names ``llm_shared.models.LLMSettings`` used to read on its own), read by a lowest-priority
source: an ``AUTOBOT_*`` name in ANY source (process env or ``.env``) beats a legacy name in ANY source.

An unparseable or non-finite value ("abc", "nan") never fails the config load: it logs a warning and the default is
used, the same posture as the sibling lenient settings (``ssot_tracing_settings``).

This is a leaf module: it imports nothing from ``ssot_config`` / ``ssot_constants``, so ``ssot_config`` can inherit it
without a cycle. The defaults live here and ``ssot_constants.ModelConfig.DEFAULT_TEMPERATURE`` / ``DEFAULT_TOP_P``
re-export them, so ``ModelConfig`` stays the name the rest of the code reads.
"""

from __future__ import annotations

import logging
import math
import sys
from typing import Any

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

from autobot_shared.logging_once import log_once
from autobot_shared.paths import project_root

# stdlib logger: this is a leaf under ssot_config, and get_logger reads config (an import cycle, #23026)
logger = logging.getLogger(__name__)


def register_logger() -> None:
    """Register this module's logger with the logging manager once the config import is over (#23538).

    ``get_logger`` re-enters config, so it cannot run while this module is imported; a stdlib logger left
    unregistered never gets the shared file handler, and a warning after startup would miss the backend log. It
    is the same logger object either way: this only attaches the handlers. While config is still loading (or
    where no ``config_manager`` exists) it does nothing, and the warning goes to the root handlers as before.
    """
    config_module = sys.modules.get("config")
    if config_module is None or not hasattr(config_module, "config_manager"):
        return
    from autobot_shared.logging_manager import get_logger

    get_logger(__name__)


DEFAULT_TEMPERATURE: float = 0.7
DEFAULT_TOP_P: float = 0.9

# String literals in the ``validation_alias`` below, so the env-alias census (#17419) reads them.
TEMPERATURE_ENV = "AUTOBOT_LLM_TEMPERATURE"
TOP_P_ENV = "AUTOBOT_LLM_TOP_P"

#: Canonical name to its deprecated spelling.
LEGACY_OF = {TEMPERATURE_ENV: "LLM_TEMPERATURE", TOP_P_ENV: "LLM_TOP_P"}


class LegacySamplingSource(PydanticBaseSettingsSource):
    """Lowest-priority source: a deprecated name (process env, then ``.env``) fills a field only if no source set it.

    ``AliasChoices`` orders names inside one source, not across sources, so aliasing both names would let a legacy
    name in the process env beat the canonical name in ``.env``. Here the fields alias only the canonical name, and
    this source, last in the tuple, is overridden by any higher source that carries the canonical name (#23428).
    """

    def __init__(self, settings_cls: type[BaseSettings], *name_sources: Any):
        super().__init__(settings_cls)
        self._name_sources = name_sources  # the env source, then the dotenv source: their ``env_vars`` are read

    def get_field_value(self, field: Any, field_name: str) -> tuple[Any, str, bool]:
        return None, field_name, False

    def _legacy_value(self, legacy: str) -> str | None:
        for source in self._name_sources:
            value = source.env_vars.get(legacy.lower())  # both sources are case-insensitive: keys are lower-cased
            if value is not None:
                return value
        return None

    def __call__(self) -> dict[str, Any]:
        data: dict[str, Any] = {}
        for canonical, legacy in LEGACY_OF.items():
            value = None if canonical in self.current_state else self._legacy_value(legacy)
            if value is not None:
                log_once(
                    logger,
                    logging.WARNING,
                    f"deprecated-env:{legacy}",
                    "%s is deprecated; set %s instead (the %s value is still honoured)",
                    legacy,
                    canonical,
                    legacy,
                )
                data[canonical] = value
        return data


class LegacySamplingSettings(BaseSettings):
    """Base of a settings model whose sampling fields alias only the ``AUTOBOT_*`` names (see the source above)."""

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        legacy = LegacySamplingSource(settings_cls, env_settings, dotenv_settings)
        return init_settings, env_settings, dotenv_settings, file_secret_settings, legacy


def coerce_sampling(value: Any, default: float, name: str) -> float:
    """*value* as a finite float; empty, unparseable or non-finite falls back to *default* with a warning."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = math.nan
    if not math.isfinite(number):
        register_logger()
        logger.warning("Ignoring invalid %s value %r; using the default %s", name, value, default)
        return default
    return number


class LlmSamplingSettings(LegacySamplingSettings):
    """``config.misc.llm_temperature`` / ``llm_top_p``; read as ``config.llm_temperature`` / ``config.llm_top_p``."""

    model_config = SettingsConfigDict(env_file=str(project_root() / ".env"), env_file_encoding="utf-8", extra="ignore")

    llm_temperature: float = Field(default=DEFAULT_TEMPERATURE, validation_alias="AUTOBOT_LLM_TEMPERATURE")
    llm_top_p: float = Field(default=DEFAULT_TOP_P, validation_alias="AUTOBOT_LLM_TOP_P")

    @field_validator("llm_temperature", "llm_top_p", mode="before")
    @classmethod
    def _lenient(cls, value: Any, info: Any) -> float:
        canonical = TEMPERATURE_ENV if info.field_name == "llm_temperature" else TOP_P_ENV
        return coerce_sampling(value, cls.model_fields[info.field_name].default, canonical)
