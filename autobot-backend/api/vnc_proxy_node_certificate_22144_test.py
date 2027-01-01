# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every connection of the VNC proxy to the desktop node checks its certificate against the fleet's CA (#22144).

Nodes have their certificate from the fleet's own CA, which no system trust store holds. With aiohttp's default
check the page, its files, the status probe and the desktop's socket were all refused.
"""

from __future__ import annotations

import subprocess
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from api import vnc_proxy

_ENDPOINT = "https://desk.example.test:6080"
_USER = {"username": "alice"}


@pytest.fixture
def fleet_ca(tmp_path, monkeypatch):
    """A CA file named the way the backend's environment names it."""
    path = tmp_path / "ca-cert.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=Test Fleet CA"]
        + ["-keyout", str(tmp_path / "ca-key.pem"), "-out", str(path)],
        check=True,
        capture_output=True,
    )
    monkeypatch.setenv("AUTOBOT_TLS_CA_PATH", str(path))
    monkeypatch.setattr(vnc_proxy.config.misc, "tls_ca_path", "")
    monkeypatch.setattr(vnc_proxy, "_upstream_endpoint", AsyncMock(return_value=_ENDPOINT))
    vnc_proxy._node_tls.cache_clear()
    yield
    vnc_proxy._node_tls.cache_clear()


def _trusts_the_fleet_ca(context) -> bool:
    return any((("commonName", "Test Fleet CA"),) in ca["subject"] for ca in context.get_ca_certs())


class _Answer:
    status = 200
    headers = {"Content-Type": "text/javascript"}

    async def read(self):
        return b""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


@pytest.mark.parametrize(
    "ask",
    [
        lambda: vnc_proxy.get_vnc_client("desktop", current_user=_USER),
        lambda: vnc_proxy.proxy_vnc_assets("desktop", "core/rfb.js", current_user=_USER),
        lambda: vnc_proxy.probe_vnc_status("desktop"),
    ],
    ids=["page", "file", "status"],
)
async def test_a_fetch_from_the_node_trusts_the_fleet_ca(fleet_ca, ask):
    client = MagicMock(get=AsyncMock(return_value=_Answer()))
    with patch("api.vnc_proxy.get_http_client", return_value=client):
        await ask()
    context = client.get.await_args.kwargs["ssl"]
    assert _trusts_the_fleet_ca(context) and context.check_hostname


async def test_the_desktops_socket_trusts_the_fleet_ca(fleet_ca):
    connection = MagicMock(__aenter__=AsyncMock(), __aexit__=AsyncMock(return_value=False))
    session = MagicMock(ws_connect=MagicMock(return_value=connection))
    tracked = MagicMock(__aenter__=AsyncMock(return_value=session), __aexit__=AsyncMock(return_value=False))
    client = MagicMock(tracked_session=MagicMock(return_value=tracked))
    with (
        patch("api.vnc_proxy.enforce_ws_origin", AsyncMock(return_value=True)),
        patch("api.vnc_proxy.enforce_ws_desktop_auth", AsyncMock(return_value=_USER)),
        patch("api.vnc_proxy.accept_websocket", AsyncMock()),
        patch("api.vnc_proxy.resolve_desktop_vm", AsyncMock()),
        patch("api.vnc_proxy.record_observation", AsyncMock()),
        patch("api.vnc_proxy.assert_egress_policy", AsyncMock()),
        patch("api.vnc_proxy._authenticate_then_relay", AsyncMock()),
        patch("api.vnc_proxy.get_http_client", return_value=client),
    ):
        await vnc_proxy.websocket_proxy(MagicMock(close=AsyncMock()), "desktop")
    assert _trusts_the_fleet_ca(session.ws_connect.call_args.kwargs["ssl"])


def test_the_files_of_one_node_share_one_context(fleet_ca):
    """aiohttp keeps a connection per context: one per file would open a new connection for every file."""
    assert vnc_proxy._node_tls(_ENDPOINT) is vnc_proxy._node_tls(_ENDPOINT)
