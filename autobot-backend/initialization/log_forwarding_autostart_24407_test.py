# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Log forwarding starts with the backend only where an administrator set a destination up (#24407)."""

import threading
from types import SimpleNamespace

import pytest

import api.log_forwarding as log_forwarding
from initialization import lifespan


def _forwarder(
    monkeypatch: pytest.MonkeyPatch, *, auto_start: bool, enabled: list[bool], url: str = "tcp://collector:514"
) -> threading.Event:
    """Stand a forwarder in for the real one; the event is set when it is started."""
    started = threading.Event()
    destinations = {
        str(i): SimpleNamespace(config=SimpleNamespace(enabled=on, url=url, file_path=""))
        for i, on in enumerate(enabled)
    }
    fake = SimpleNamespace(auto_start=auto_start, destinations=destinations, start=started.set)

    async def _get() -> SimpleNamespace:
        return fake

    monkeypatch.setattr(log_forwarding, "_get_forwarder", _get)
    monkeypatch.setattr(log_forwarding, "LogForwarder", object)
    return started


@pytest.mark.asyncio
async def test_a_configured_destination_is_started_off_the_event_loop(monkeypatch) -> None:
    started = _forwarder(monkeypatch, auto_start=True, enabled=[True])

    await lifespan._init_log_forwarding()

    assert started.wait(timeout=5)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("auto_start", "enabled"), [(True, []), (True, [False]), (False, [True])], ids=["none", "disabled", "auto-off"]
)
async def test_nothing_is_forwarded_that_nobody_set_up(monkeypatch, auto_start: bool, enabled: list) -> None:
    started = _forwarder(monkeypatch, auto_start=auto_start, enabled=enabled)

    await lifespan._init_log_forwarding()

    assert not started.is_set()


@pytest.mark.asyncio
async def test_an_enabled_destination_with_no_address_starts_nothing(monkeypatch) -> None:
    started = _forwarder(monkeypatch, auto_start=True, enabled=[True], url="")

    await lifespan._init_log_forwarding()

    assert not started.is_set()
