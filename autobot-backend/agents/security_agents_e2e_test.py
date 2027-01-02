#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The security scanning and network discovery agents, asserted on their own results (#23563).

A scan result is either a success carrying the fields its task promises, or a failure carrying a message that says
why (a host without nmap fails that way). Anything else, or a scan of an external target that succeeds, fails here.
"""

import sys

import aiohttp

from autobot_shared.ssot_config import config

sys.path.append(config.project_root)

from agents.network_discovery_agent import network_discovery_agent
from agents.security_scanner_agent import security_scanner_agent
from tests.test_helpers import live_backend_url


def _assert_outcome(result: dict, success_keys: tuple[str, ...]) -> None:
    """A success carries every key in success_keys; a failure carries a message."""
    assert isinstance(result, dict) and result.get("status"), f"the agent returned no status: {result}"
    if result["status"] == "success":
        missing = [key for key in success_keys if key not in result]
        assert not missing, f"a successful result is missing {missing}: {sorted(result)}"
    else:
        assert result.get("message"), f"a failed result explains nothing: {result}"


async def test_security_scanner_port_scan():
    """A localhost port scan returns its open-port list on success."""
    result = await security_scanner_agent.execute(
        "Scan localhost for open ports", {"scan_type": "port_scan", "target": "127.0.0.1", "ports": "1-1000"}
    )
    _assert_outcome(result, ("open_ports",))
    if result["status"] == "success":
        assert isinstance(result["open_ports"], list)


async def test_security_scanner_service_detection():
    """Service detection on localhost returns its service list on success."""
    result = await security_scanner_agent.execute(
        "Detect services on localhost",
        {"scan_type": "service_detection", "target": "127.0.0.1", "ports": "22,80,443,8001"},
    )
    _assert_outcome(result, ("services",))


async def test_security_scanner_refuses_external_targets():
    """A scan of an external host is refused with a reason, never run."""
    result = await security_scanner_agent.execute("Scan google.com", {"scan_type": "port_scan", "target": "google.com"})
    assert result.get("status") != "success", f"an external target was scanned: {result}"
    assert result.get("message"), "the refusal carries no reason"


async def test_network_discovery_host_discovery():
    """Host discovery on the loopback range returns its hosts on success."""
    result = await network_discovery_agent.execute(
        "Discover hosts on local network",
        {"task_type": "host_discovery", "network": "127.0.0.0/24", "methods": ["ping"]},
    )
    _assert_outcome(result, ("hosts", "hosts_found"))
    if result["status"] == "success":
        assert result["hosts_found"] == len(result["hosts"])


async def test_network_discovery_network_map():
    """A network map of the loopback range carries its map and host total on success."""
    result = await network_discovery_agent.execute(
        "Create network map", {"task_type": "network_map", "network": "127.0.0.0/24"}
    )
    _assert_outcome(result, ("network_map", "total_hosts"))


async def test_network_discovery_asset_inventory():
    """An asset inventory of the loopback range carries its categories and total on success."""
    result = await network_discovery_agent.execute(
        "Create asset inventory", {"task_type": "asset_inventory", "network": "127.0.0.0/24"}
    )
    _assert_outcome(result, ("categories", "total_assets"))


async def test_workflow_integration():
    """A security scan request to the workflow endpoint answers 200 with a workflow id."""
    request = {"message": "scan localhost for open ports and vulnerabilities", "chat_id": "test_security_scan"}
    async with aiohttp.ClientSession() as session:
        async with session.post(live_backend_url() + "/api/workflow/execute", json=request) as response:
            assert response.status == 200, f"execute answered {response.status}: {await response.text()}"
            result = await response.json()
    assert result.get("workflow_id") or result.get("workflow_response"), f"no workflow came back: {result}"
