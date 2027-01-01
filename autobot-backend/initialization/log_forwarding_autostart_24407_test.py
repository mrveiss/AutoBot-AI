# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Log forwarding starts with the backend only where an administrator set a destination up (#24407)."""

import asyncio
from pathlib import Path

import pytest

import api.log_forwarding as log_forwarding
from initialization import lifespan
from services.log_forwarding.destination_config import DestinationConfig, DestinationType
from services.log_forwarding.factory import create_destination
from services.log_forwarding.service import LogForwarder


class _NoSources:
    """Stands in for the log files and containers: this test is about whether anything starts."""

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None


def _forwarder(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    auto_start: bool,
    enabled: list[bool],
    url: str = "tcp://collector:514",
) -> asyncio.Event:
    """Stand a forwarder in for the real one; the event is set when it is started."""
    started = asyncio.Event()
    forwarder = LogForwarder(config_path=str(tmp_path / "log_forwarding.json"), sources=_NoSources())
    for i, on in enumerate(enabled):
        config = DestinationConfig(name=str(i), type=DestinationType.SYSLOG, enabled=on, url=url)
        forwarder.destinations[config.name] = create_destination(config)
    forwarder.auto_start = auto_start
    real_start = forwarder.start

    async def _start() -> bool:
        if result := await real_start():
            started.set()
            await forwarder.stop()
        return result

    async def _get() -> LogForwarder:
        return forwarder

    monkeypatch.setattr(forwarder, "start", _start)
    monkeypatch.setattr(log_forwarding, "_get_forwarder", _get)
    return started


@pytest.mark.asyncio
async def test_a_configured_destination_is_started(monkeypatch, tmp_path) -> None:
    started = _forwarder(monkeypatch, tmp_path, auto_start=True, enabled=[True])

    await lifespan._init_log_forwarding()

    assert started.is_set()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("auto_start", "enabled"), [(True, []), (True, [False]), (False, [True])], ids=["none", "disabled", "auto-off"]
)
async def test_nothing_is_forwarded_that_nobody_set_up(monkeypatch, tmp_path, auto_start: bool, enabled: list) -> None:
    started = _forwarder(monkeypatch, tmp_path, auto_start=auto_start, enabled=enabled)

    await lifespan._init_log_forwarding()

    assert not started.is_set()


@pytest.mark.asyncio
async def test_an_enabled_destination_with_no_address_starts_nothing(monkeypatch, tmp_path) -> None:
    started = _forwarder(monkeypatch, tmp_path, auto_start=True, enabled=[True], url="")

    await lifespan._init_log_forwarding()

    assert not started.is_set()
