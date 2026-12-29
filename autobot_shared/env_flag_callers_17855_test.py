# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Shared callers read their flags like every other setting (#17855)."""

import pytest

from autobot_shared.env_registry import env
from autobot_shared.redis_management.endpoint import redis_tls_port
from autobot_shared.tls import tls_verify_enabled


@pytest.mark.parametrize(("value", "on"), [("1", True), ("yes", True), ("on", True), ("false", False), ("0", False)])
def test_redis_tls_switch(monkeypatch, value: str, on: bool) -> None:
    monkeypatch.setenv("AUTOBOT_REDIS_TLS_ENABLED", value)
    monkeypatch.setenv("AUTOBOT_REDIS_TLS_PORT", "6399")
    assert redis_tls_port() == (6399 if on else None)


@pytest.mark.parametrize(("value", "verify"), [("1", False), ("on", False), ("", True), ("ture", True)])
def test_tls_verification_opt_out(monkeypatch, value: str, verify: bool) -> None:
    monkeypatch.setenv("AUTOBOT_SKIP_TLS_VERIFY", value)
    assert tls_verify_enabled() is verify


def test_a_blank_registered_flag_keeps_its_default(monkeypatch) -> None:
    monkeypatch.setenv("AUTOBOT_FFMPEG_NETWORK_ISOLATION", "")
    assert env("AUTOBOT_FFMPEG_NETWORK_ISOLATION") is True
