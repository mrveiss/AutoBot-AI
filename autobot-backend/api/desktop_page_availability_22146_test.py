# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Advanced Control says whether the one VNC desktop can be viewed, not what lies on the backend's disk (#22146)."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from api import desktop_page_availability, vnc_proxy
from tests._advanced_control_behaviour_doubles import BASE, control_client, install_advanced_control_doubles


@pytest.mark.parametrize(
    ("desktop", "answer"),
    [
        ({"return_value": {"accessible": True}}, True),
        ({"return_value": {"accessible": False}}, False),
        ({"side_effect": HTTPException(404, detail={"code": "desktop_vm_unavailable"})}, False),
        ({"side_effect": HTTPException(503, detail={"code": "slm_registry_unavailable"})}, None),
    ],
    ids=["page served", "node does not answer", "no node registered", "registry unreadable"],
)
async def test_the_answer_is_the_desktop_nodes(monkeypatch, desktop, answer):
    probe = AsyncMock(**desktop)
    monkeypatch.setattr(desktop_page_availability, "probe_vnc_status", probe)
    assert await desktop_page_availability.desktop_page_available() is answer
    probe.assert_awaited_once_with("desktop")


@pytest.mark.parametrize("answer", [True, False])
def test_every_route_gives_that_answer_whatever_is_installed_here(monkeypatch, answer):
    ns = install_advanced_control_doubles(monkeypatch)
    ns.desktop.vnc_manager.novnc_available = not answer
    ns.desktop.get_system_capabilities.return_value = {"vnc_available": True, "novnc_available": not answer}
    probe = AsyncMock(return_value={"accessible": answer})
    monkeypatch.setattr(desktop_page_availability, "probe_vnc_status", probe)
    client = control_client()

    capabilities = client.get(f"{BASE}/streaming/capabilities").json()
    health = client.get(f"{BASE}/system/health").json()
    system = client.get(f"{BASE}/system/status").json()["system_status"]["streaming_capabilities"]

    assert [found["novnc_available"] for found in (capabilities, health, system)] == [answer] * 3
    assert capabilities["vnc_available"] is True


def test_the_type_asked_for_is_the_registered_desktop():
    """The probe of any other type would go to a fixed address instead of the node with the role."""
    assert desktop_page_availability.DESKTOP_VNC in vnc_proxy.REGISTRY_VNC_TYPES
