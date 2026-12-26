# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An unreadable project ``.env`` is logged as unknown overrides, never as no overrides (#19749)."""

import logging

import pytest

from autobot_shared import paths
from autobot_shared.redis_management import database_overrides as overrides

_VAR = f"{overrides.ENV_PREFIX}KNOWLEDGE"


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "project_root", lambda: tmp_path)
    monkeypatch.delenv(_VAR, raising=False)
    return tmp_path


def _errors(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == overrides.__name__ and r.levelno == logging.ERROR]


def test_an_unreadable_env_logs_an_error_and_keeps_the_process_environment(root, monkeypatch, caplog) -> None:
    (root / ".env").write_bytes(f"{_VAR}=9\n".encode("utf-8") + b"X=\xff\n")
    monkeypatch.setenv(_VAR, "7")
    with caplog.at_level(logging.ERROR, logger=overrides.__name__):
        source = overrides.override_source()  # must not raise: it runs at import
    assert source[_VAR] == "7"
    assert [m for m in _errors(caplog) if "cannot be read" in m and "NOT applied" in m]


def test_an_env_that_is_a_directory_is_an_error_not_no_overrides(root, caplog) -> None:
    (root / ".env").mkdir()
    with caplog.at_level(logging.ERROR, logger=overrides.__name__):
        assert _VAR not in overrides.override_source()
    assert [m for m in _errors(caplog) if "cannot be read" in m]


def test_a_missing_env_is_no_overrides_and_no_error(root, caplog) -> None:
    with caplog.at_level(logging.ERROR, logger=overrides.__name__):
        assert _VAR not in overrides.override_source()
    assert _errors(caplog) == []


def test_a_readable_env_still_supplies_the_override(root) -> None:
    (root / ".env").write_text(f"{_VAR}=9\n", encoding="utf-8")
    assert overrides.override_source()[_VAR] == "9"
