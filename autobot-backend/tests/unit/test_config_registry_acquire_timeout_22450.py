# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#22450: a non-positive or non-finite acquire timeout falls back to 2.0."""

import importlib

import pytest

_VAR = "AUTOBOT_CONFIG_REGISTRY_REDIS_ACQUIRE_TIMEOUT_SECONDS"


@pytest.mark.parametrize("raw", ["0", "-1", "inf", "nan"])
def test_invalid_acquire_timeout_falls_back(monkeypatch, raw):
    monkeypatch.setenv(_VAR, raw)
    from config import registry

    try:
        reloaded = importlib.reload(registry)
        assert reloaded.REDIS_ACQUIRE_TIMEOUT_SECONDS == 2.0
    finally:
        monkeypatch.delenv(_VAR)
        importlib.reload(registry)
