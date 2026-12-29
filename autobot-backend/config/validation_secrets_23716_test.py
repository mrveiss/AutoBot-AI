# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The startup check names a credential setting and never shows its value; ordinary settings keep theirs (#23716)."""

import logging

import pytest

from config import validation
from config.loader import ENV_VAR_MAPPINGS
from config.validation import log_startup_config_summary, validate_startup_config

_FILE = "dummy-" + "file-23716"  # pragma: allowlist secret
_ENV = "dummy-" + "env-23716"  # pragma: allowlist secret
_OLLAMA = ("backend", "llm", "local", "providers", "ollama", "host")


def _config(path: tuple, value) -> dict:
    config: dict = {}
    node = config
    for key in path[:-1]:
        node = node.setdefault(key, {})
    node[path[-1]] = value
    return config


@pytest.fixture(autouse=True)
def bare_environment(monkeypatch):
    for name in ENV_VAR_MAPPINGS:
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize(
    "env_var,file_value,env_value",
    [
        ("AUTOBOT_REDIS_PASSWORD", _FILE, _ENV),
        ("AUTOBOT_OLLAMA_HOST", f"http://u:{_FILE}@host.example.test", f"http://u:{_ENV}@host.example.test"),
        ("AUTOBOT_OLLAMA_HOST", "http://host.example.test", f"http://u:{_ENV}@host.example.test"),
    ],
    ids=["password", "url-both", "url-env-only"],
)
def test_an_overridden_credential_is_named_and_not_shown(monkeypatch, env_var, file_value, env_value):
    monkeypatch.setenv(env_var, env_value)
    path = tuple(ENV_VAR_MAPPINGS[env_var])

    result = validate_startup_config(_config(path, file_value))

    key = ".".join(path)
    assert any(env_var in warning and key in warning for warning in result.warnings)
    assert result.overrides[env_var] == {"key": key}
    shown = repr((result.warnings, result.errors, result.overrides))
    assert _FILE not in shown and _ENV not in shown


def test_an_ordinary_override_keeps_both_values(monkeypatch):
    monkeypatch.setenv("AUTOBOT_OLLAMA_HOST", "http://two.example.test")

    result = validate_startup_config(_config(_OLLAMA, "http://one.example.test"))

    assert result.overrides["AUTOBOT_OLLAMA_HOST"]["file_value"] == "http://one.example.test"
    assert any("one.example.test" in w and "two.example.test" in w for w in result.warnings)


def test_the_summary_does_not_log_a_password_in_a_url(monkeypatch, caplog):
    monkeypatch.setattr(validation.logger, "propagate", True)

    with caplog.at_level(logging.INFO, logger=validation.__name__):
        log_startup_config_summary(_config(_OLLAMA, f"http://u:{_FILE}@host.example.test"))

    assert "ollama=(not shown)" in caplog.text and _FILE not in caplog.text
