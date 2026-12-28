# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Flag sites read ``on`` as on, and the OpenAI-compatible token estimate counts CJK text (#17855)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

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


@pytest.mark.parametrize("text", ["Yes", "a", "   "])
def test_short_non_empty_text_is_never_counted_as_free(text):
    assert _estimate_tokens(text) == 1


@pytest.mark.parametrize(("raw", "expected"), [(None, False), ("", False), ("ture", False), ("on", True), ("0", False)])
def test_the_firewall_blocks_unless_escalation_is_switched_on(monkeypatch, raw, expected):
    if raw is None:
        monkeypatch.delenv("AUTOBOT_FIREWALL_ESCALATE", raising=False)
    else:
        monkeypatch.setenv("AUTOBOT_FIREWALL_ESCALATE", raw)
    # A private copy: reloading the real module would replace classes other tests hold.
    path = Path(__file__).resolve().parents[1] / "security" / "content_firewall.py"
    spec = importlib.util.spec_from_file_location("_content_firewall_17855", path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    assert module._ESCALATE_INSTEAD_OF_BLOCK is expected
