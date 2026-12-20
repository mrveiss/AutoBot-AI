# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An applied env override is logged by name and target path, never by value (#23427).

``apply_env_overrides`` used to log ``"<VAR> = <value>"`` for every mapped variable, so
``AUTOBOT_REDIS_PASSWORD`` reached the backend log in clear text. These tests feed every mapped
variable a unique marker value and assert that no marker appears in the captured log, while the
variable names still do. That way the override stays visible for diagnosis.
"""

import logging

import pytest

from config.loader import ENV_VAR_MAPPINGS, apply_env_overrides

_MARKER = "leak-marker-23427"
_FAKE_PASSWORD = "s3cret-23427"  # pragma: allowlist secret (a test marker, not a credential)


@pytest.fixture
def every_mapped_var_set(monkeypatch):
    """Each mapped env var gets its own marker value; returns {var: value}."""
    values = {var: f"{_MARKER}-{i}" for i, var in enumerate(sorted(ENV_VAR_MAPPINGS))}
    for var, value in values.items():
        monkeypatch.setenv(var, value)
    return values


def test_no_override_value_reaches_the_log(every_mapped_var_set, caplog):
    caplog.set_level(logging.DEBUG, logger="config.loader")
    apply_env_overrides({})
    assert _MARKER not in caplog.text, "an env override value was logged (#23427)"


def test_the_redis_password_value_never_appears(monkeypatch, caplog):
    monkeypatch.setenv("AUTOBOT_REDIS_PASSWORD", _FAKE_PASSWORD)
    caplog.set_level(logging.DEBUG, logger="config.loader")
    merged = apply_env_overrides({})
    assert _FAKE_PASSWORD not in caplog.text
    assert merged["memory"]["redis"]["password"] == _FAKE_PASSWORD, "the override itself still applies"


def test_the_override_is_still_reported_by_name(every_mapped_var_set, caplog):
    """Contrast: the log is not simply silenced; each applied variable is named with its target path."""
    caplog.set_level(logging.INFO, logger="config.loader")
    apply_env_overrides({})
    assert "AUTOBOT_REDIS_PASSWORD -> memory.redis.password" in caplog.text
    assert all(var in caplog.text for var in every_mapped_var_set)
