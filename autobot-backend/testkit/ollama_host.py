# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Set what ``AUTOBOT_OLLAMA_HOST`` chose, for one test (#18357)."""

import pytest

from autobot_shared.ssot_config import config


def choose_ollama_host(monkeypatch: pytest.MonkeyPatch, host: str | None) -> None:
    """Remember *host* as the chosen one, as from the environment or ``.env``; None for no choice.

    Not ``monkeypatch.setattr``: since pytest 9.2 undoing it deletes a pydantic private attribute from the shared
    object, and every later test in that process fails.
    """
    monkeypatch.setitem(config.ollama_inputs.__pydantic_private__, "_chosen_host", host)
