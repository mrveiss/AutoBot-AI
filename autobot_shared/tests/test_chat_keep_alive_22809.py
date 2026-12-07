# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The configured model idle timeout rides every request to the chat model, as a top-level field (#22809)."""

from __future__ import annotations

from autobot_shared import chat_model_context as mod


def test_unset_sends_nothing(monkeypatch):
    monkeypatch.delenv(mod.CHAT_KEEP_ALIVE_ENV, raising=False)
    assert mod.chat_keep_alive_field("m", reuses_chat=True) == {}


def test_set_is_sent_to_the_chat_model(monkeypatch):
    monkeypatch.setenv(mod.CHAT_KEEP_ALIVE_ENV, "30m")
    assert mod.chat_keep_alive_field("m", reuses_chat=True) == {"keep_alive": "30m"}


def test_other_model_keeps_its_own(monkeypatch):
    monkeypatch.setenv(mod.CHAT_KEEP_ALIVE_ENV, "30m")
    monkeypatch.setattr(mod, "is_chat_model", lambda model: False)
    assert mod.chat_keep_alive_field("other") == {}
