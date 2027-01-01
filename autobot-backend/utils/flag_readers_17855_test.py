# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The last inline flag readers use ``env_utils``, so ``off`` and ``true`` mean what they say (#17855)."""

from pathlib import Path

import pytest

from autobot_shared.ssot_config import config
from autobot_shared.testkit.module_loader import load_module_from_path

_BACKEND = Path(__file__).resolve().parents[1]


def _fresh(name: str, rel: str):
    """A private copy of a module whose flag is read at import time."""
    return load_module_from_path(name, _BACKEND / rel, transient=True)


@pytest.mark.parametrize(("raw", "expected"), [("off", False), ("", True), ("0", False), ("yes", True)])
def test_the_robots_flag(monkeypatch, raw: str, expected: bool):
    monkeypatch.setenv("AUTOBOT_CONTENT_REACH_RESPECT_ROBOTS", raw)
    assert _fresh("url_guard_17855", "content_reach/_url_guard.py")._RESPECT_ROBOTS is expected


@pytest.mark.parametrize(("raw", "expected"), [("true", True), ("1", True), ("", False), ("off", False)])
def test_the_run_jwt_enforce_flag(monkeypatch, raw: str, expected: bool):
    monkeypatch.setattr(config.misc, "mcp_run_jwt_enforce", raw)
    worker = _fresh("worker_entrypoint_17855", "services/mcp_bridge_workers/worker_entrypoint.py")
    assert worker._JWT_ENFORCE is expected


def test_the_fail_open_flag_accepts_every_true_word(monkeypatch):
    from services import run_jwt

    monkeypatch.setenv("RUN_JWT_REDIS_FAIL_OPEN", "true")
    assert run_jwt._unavailable("redis down") is False
