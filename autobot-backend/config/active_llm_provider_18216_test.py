# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One definition of the active LLM provider: ``resolve_active_llm`` (#18216)."""

import pytest

from autobot_shared.ssot_config import config as ssot_config
from config.model_config import resolve_active_llm
from config.settings_merge_test import _manager


def _llm(**llm) -> dict:
    return {"backend": {"llm": llm}}


@pytest.mark.parametrize(
    "saved, expected",
    [
        (_llm(provider_type="local", local={"provider": "lmstudio"}), "lmstudio"),
        (_llm(provider_type="cloud", cloud={"provider": "anthropic"}), "anthropic"),
        ({}, "ollama"),
    ],
    ids=["local", "cloud", "empty"],
)
def test_the_method_answers_as_resolve_active_llm_does(tmp_path, saved: dict, expected: str) -> None:
    manager = _manager(tmp_path, saved)

    assert manager.get_active_provider() == resolve_active_llm(manager.get_llm_config())[0] == expected


def test_neither_the_old_key_nor_the_environment_provider_chooses(tmp_path, monkeypatch) -> None:
    """The Settings panel's choice decides; ``AUTOBOT_LLM_PROVIDER`` is the chat and agent default, not this."""
    monkeypatch.setattr(ssot_config.llm, "provider", "anthropic")
    manager = _manager(tmp_path, _llm(active_provider="openai"))

    assert manager.get_active_provider() == "ollama"
