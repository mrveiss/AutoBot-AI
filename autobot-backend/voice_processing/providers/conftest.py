# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Speech-provider tests run against an in-memory vault, never the environment or a real vault (#23409)."""

from __future__ import annotations

from collections.abc import Callable

import pytest


@pytest.fixture(autouse=True)
def speech_vault(monkeypatch) -> Callable[[str, str], None]:
    """An empty, reachable vault; the returned ``store(name, value)`` stores or rotates a key in it."""
    import services.provider_key_vault as vault_mod

    keys: dict[str, str] = {}
    monkeypatch.setattr(vault_mod, "_hydrated_keys", keys)
    monkeypatch.setattr(vault_mod, "_vault_state", vault_mod.VAULT_REACHABLE)
    monkeypatch.setattr(vault_mod, "_unreadable_keys", set())

    def store(name: str, value: str) -> None:
        keys[name] = value

    return store
