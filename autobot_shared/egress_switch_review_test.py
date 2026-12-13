# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Review follow-ups for the external-APIs privacy switch and the internal-origin cache (#19822)."""

import socket
from unittest.mock import AsyncMock

import pytest

from autobot_shared import egress_allowlist as al
from autobot_shared.http_egress_guard import EgressBlockedError, _assert_egress_allowed, assert_public_egress

PUBLIC_IP = "93.184.216.34"


@pytest.fixture(autouse=True)
def _clean_state():
    al.reset_internal_origin_state()
    yield
    al.reset_internal_origin_state()


@pytest.fixture
def pinned_internal(monkeypatch):
    monkeypatch.setattr(al, "_ssot_service_urls", lambda: ["http://127.0.0.1:8001", "http://127.0.0.1:11434"])


def _fake_dns(monkeypatch, ip):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(socket.AF_INET, 0, 0, "", (ip, 0))])


@pytest.mark.asyncio
async def test_switch_invalid_value_warns_and_fails_closed(monkeypatch, caplog):
    """#19822: a non-boolean switch value reads as on and says so in the log."""
    monkeypatch.setenv("AUTOBOT_DISABLE_EXTERNAL_APIS", "treu")
    _fake_dns(monkeypatch, PUBLIC_IP)
    with caplog.at_level("WARNING"):
        with pytest.raises(EgressBlockedError, match="AUTOBOT_DISABLE_EXTERNAL_APIS"):
            await assert_public_egress("https://api.example.com/v1")
    assert "AUTOBOT_DISABLE_EXTERNAL_APIS" in caplog.text and "fail closed" in caplog.text


@pytest.mark.asyncio
async def test_switch_on_private_then_public_dns_is_decided_by_one_lookup(monkeypatch):
    """#19822: the host is resolved once, so a private answer then a public one cannot slip a decision apart."""
    monkeypatch.setenv("AUTOBOT_DISABLE_EXTERNAL_APIS", "true")
    answers = iter(["10.1.2.3", PUBLIC_IP, PUBLIC_IP])
    calls = []

    def private_then_public(*a, **k):
        calls.append(a)
        return [(socket.AF_INET, 0, 0, "", (next(answers), 0))]

    monkeypatch.setattr(socket, "getaddrinfo", private_then_public)
    await _assert_egress_allowed("https://rebind.example.com/v1", allow_private=True)
    assert len(calls) == 1
    with pytest.raises(EgressBlockedError):  # the next resolution is public: refused, not mixed with the first
        await _assert_egress_allowed("https://rebind.example.com/v1", allow_private=True)


@pytest.mark.asyncio
async def test_a_failed_provider_refresh_is_not_complete_coverage():
    """#19822: a provider that raised leaves the cache warm-looking but incomplete; the snapshot is withheld."""
    al.register_internal_origin_provider(AsyncMock(side_effect=RuntimeError("down")))
    assert al.internal_origins_snapshot_if_complete() is None  # cold
    await al.internal_origins()
    assert not al.internal_origin_cache_warm()
    assert al.internal_origins_snapshot_if_complete() is None  # refreshed, but a provider was lost


@pytest.mark.asyncio
async def test_complete_snapshot_returns_providers_after_clean_refresh(pinned_internal):
    assert al.internal_origins_snapshot_if_complete() == al.static_internal_origins()  # no providers: nothing missing
    al.register_internal_origin_provider(AsyncMock(return_value=["http://10.9.9.9:8095"]))
    assert al.internal_origins_snapshot_if_complete() is None
    await al.internal_origins()
    assert "http://10.9.9.9:8095" in al.internal_origins_snapshot_if_complete()
