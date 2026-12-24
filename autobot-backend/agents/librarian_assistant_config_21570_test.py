# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""LibrarianAssistant reads the runtime settings, not the SSOT proxy (#21570).

``from config import config`` bound the SSOT proxy, which has no ``get_nested()``, so every
real construction raised AttributeError. The other tests bypass ``__init__``, which is why
none of them saw it; these run the real constructor.
"""

from __future__ import annotations

import pytest

import agents.librarian_assistant as librarian_module


class _Settings:
    def __init__(self, values: dict) -> None:
        self._values = values

    def get_nested(self, key: str, default=None):
        return self._values.get(key, default)


@pytest.fixture(autouse=True)
def _no_llm(monkeypatch):
    monkeypatch.setattr(librarian_module, "get_llm_service", lambda: object())


def test_the_real_constructor_works_with_the_real_config_manager():
    assistant = librarian_module.LibrarianAssistant()
    assert assistant.config is librarian_module.config_manager
    assert assistant.trusted_domains


def test_configured_values_reach_the_assistant(monkeypatch):
    configured = _Settings({"librarian_assistant.max_search_results": 9, "librarian_assistant.enabled": False})
    monkeypatch.setattr(librarian_module, "config_manager", configured)
    assistant = librarian_module.LibrarianAssistant()
    assert (assistant.max_search_results, assistant.enabled) == (9, False)
    assert assistant.max_content_length == 2000, "an unset key keeps its default"
