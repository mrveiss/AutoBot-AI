# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Speech-provider tests store keys in the shared empty vault state, never the environment (#23409).

The vault internals are patched in one place, ``testkit.provider_key_vault_state`` (an autouse fixture in the
backend ``conftest.py``); this fixture only adds the ``store`` helper on top of it.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest


@pytest.fixture
def speech_vault(empty_reachable_provider_key_vault) -> Callable[[str, str], None]:
    """``store(name, value)`` stores or rotates a key in the empty, reachable vault."""
    import services.provider_key_vault as vault_mod

    def store(name: str, value: str) -> None:
        vault_mod._hydrated_keys[name] = value

    return store
