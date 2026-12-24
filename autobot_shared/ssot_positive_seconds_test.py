# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A setting reaches its readers in a form they can use: durations and the embedding provider (#19730)."""

from __future__ import annotations

import os
from unittest.mock import patch

import pytest

from autobot_shared.ssot_config import LLMConfig, TimeoutConfig


@pytest.mark.parametrize("unusable", ["0", "-1", "nan", "inf"])
def test_an_unusable_number_of_seconds_falls_back_to_the_default(unusable, caplog) -> None:
    """Zero switches an aiohttp deadline off and ``int(nan)`` raises, so neither reaches a reader."""
    fields = {f.alias: name for name, f in TimeoutConfig.model_fields.items() if f.annotation is float}
    assert {"AUTOBOT_TIMEOUT_HTTP", "AUTOBOT_TIMEOUT_CONNECT", "AUTOBOT_TIMEOUT_MCP_CALL"} <= set(fields)
    with patch.dict(os.environ, dict.fromkeys(fields, unusable), clear=True), caplog.at_level("WARNING"):
        config = TimeoutConfig(_env_file=None)
    for alias, name in fields.items():
        assert getattr(config, name) == TimeoutConfig.model_fields[name].default, alias
        assert alias in caplog.text


def test_a_usable_number_of_seconds_is_kept() -> None:
    """A sub-second override is valid, and the int fields are not durations in seconds."""
    env = {"AUTOBOT_TIMEOUT_CONNECT": "0.25", "AUTOBOT_API_RETRY_ATTEMPTS": "0"}
    with patch.dict(os.environ, env, clear=True):
        config = TimeoutConfig(_env_file=None)
    assert config.connect == 0.25
    assert config.api_retry_attempts == 0


def test_the_embedding_provider_is_lowercase() -> None:
    """Readers compare it with lowercase names."""
    with patch.dict(os.environ, {"AUTOBOT_LLAMAINDEX_EMBEDDING_PROVIDER": " Ollama "}, clear=True):
        assert LLMConfig(_env_file=None).llamaindex_embedding_provider == "ollama"
