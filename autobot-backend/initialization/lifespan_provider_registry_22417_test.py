# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Start-up builds the provider registry off the event loop (#22417): its AWS lookup can wait on the network."""

from __future__ import annotations

import threading
from unittest.mock import AsyncMock

import pytest

from initialization import lifespan


@pytest.mark.asyncio
async def test_the_registry_is_built_in_a_worker_thread_after_the_keys(monkeypatch) -> None:
    import services.provider_key_vault as vault_mod
    from llm_shared import provider_registry

    calls: list[tuple[str, int]] = []
    hydrate = AsyncMock(side_effect=lambda _factory: calls.append(("hydrate", threading.get_ident())) or [])
    monkeypatch.setattr(vault_mod, "hydrate_at_startup", hydrate)
    monkeypatch.setattr(
        provider_registry, "get_provider_registry", lambda: calls.append(("build", threading.get_ident()))
    )

    await lifespan._hydrate_llm_provider_keys()

    assert [name for name, _ in calls] == ["hydrate", "build"]
    assert calls[1][1] != threading.get_ident()
