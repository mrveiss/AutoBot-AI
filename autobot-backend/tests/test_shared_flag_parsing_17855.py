# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Flag sites read ``on`` as on, and the OpenAI-compatible token estimate counts CJK text (#17855)."""

from __future__ import annotations

import pytest

from api.openai_compat import _estimate_tokens
from migrations.schema_bootstrap import create_all_opted_in
from services.execution.claude_code_backend import ClaudeCodeBackend
from services.json_secrets_read import json_envelope_read_enabled
from services.llc_secrets_read import llc_envelope_read_enabled

_SITES = [
    ("AUTOBOT_DB_CREATE_ALL", create_all_opted_in),
    ("AUTOBOT_FEATURE_CLAUDE_CODE_EXECUTION", lambda: ClaudeCodeBackend._feature_flag_enabled(None)),
    ("AUTOBOT_SECRETS_JSON_UNIFIED_READ", json_envelope_read_enabled),
    ("AUTOBOT_SECRETS_LLC_UNIFIED_READ", llc_envelope_read_enabled),
]


@pytest.mark.parametrize(("name", "read"), _SITES, ids=[s[0] for s in _SITES])
@pytest.mark.parametrize(("raw", "expected"), [("on", True), (" ON ", True), ("", False), ("ture", False)])
def test_a_default_off_flag_accepts_on_and_ignores_blank_and_typos(monkeypatch, name, read, raw, expected):
    monkeypatch.setenv(name, raw)
    assert read() is expected


@pytest.mark.parametrize(("name", "read"), _SITES, ids=[s[0] for s in _SITES])
def test_a_default_off_flag_is_off_when_unset(monkeypatch, name, read):
    monkeypatch.delenv(name, raising=False)
    assert read() is False


def test_the_token_estimate_counts_cjk_text_and_keeps_empty_at_zero():
    assert _estimate_tokens("") == 0
    assert _estimate_tokens("\u6f22" * 40) == 10
