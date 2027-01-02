# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Log forwarding starts with the backend only where an administrator set a destination up (#24407, #24415)."""

import asyncio
import json

import pytest

import api.log_forwarding as log_forwarding
from initialization import lifespan
from services.log_forwarding.service import LogForwarder


class _NoSources:
    """Stands in for the log files and containers: this test is about whether anything starts."""

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None


async def _after_lifespan(monkeypatch, tmp_path, *, auto_start: bool, enabled: list, url: str = "collector:514"):
    """Run the lifespan step on a saved state; whether this worker then forwards."""
    path = tmp_path / "log_forwarding.json"
    destinations = [{"name": str(i), "type": "syslog", "enabled": on, "url": url} for i, on in enumerate(enabled)]
    saved = {"auto_start": auto_start, "destinations": destinations}
    await asyncio.to_thread(path.write_text, json.dumps(saved), encoding="utf-8")
    forwarder = LogForwarder(config_path=str(path), sources=_NoSources(), service_start="start-1")

    async def _get() -> LogForwarder:
        await forwarder.refresh()
        return forwarder

    monkeypatch.setattr(log_forwarding, "_get_forwarder", _get)
    await lifespan._init_log_forwarding()
    running = forwarder.running
    await forwarder.close()
    return running


@pytest.mark.asyncio
async def test_a_configured_destination_is_started(monkeypatch, tmp_path) -> None:
    assert await _after_lifespan(monkeypatch, tmp_path, auto_start=True, enabled=[True])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("auto_start", "enabled"), [(True, []), (True, [False]), (False, [True])], ids=["none", "disabled", "auto-off"]
)
async def test_nothing_is_forwarded_that_nobody_set_up(monkeypatch, tmp_path, auto_start: bool, enabled: list) -> None:
    assert not await _after_lifespan(monkeypatch, tmp_path, auto_start=auto_start, enabled=enabled)


@pytest.mark.asyncio
async def test_an_enabled_destination_with_no_address_starts_nothing(monkeypatch, tmp_path) -> None:
    assert not await _after_lifespan(monkeypatch, tmp_path, auto_start=True, enabled=[True], url="")
