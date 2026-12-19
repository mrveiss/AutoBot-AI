# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#22144 AC2: the noVNC client page path is one SSOT value, not a literal in the VNC proxy."""

import asyncio
import re
from pathlib import Path
from unittest.mock import patch


from api import vnc_proxy
from autobot_shared.ssot_config import PortConfig, config

_PROXY_SOURCE = Path(vnc_proxy.__file__).read_text(encoding="utf-8")


class _Response:
    status = 200

    async def read(self):
        return b"<html></html>"

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _RecordingClient:
    def __init__(self):
        self.urls = []

    async def get(self, url, **_kwargs):
        self.urls.append(url)
        return _Response()


def _fetched_urls(call):
    client = _RecordingClient()
    with patch("api.vnc_proxy.get_http_client", return_value=client):
        asyncio.run(call())
    return client.urls


def test_default_is_the_novnc_page(monkeypatch):
    monkeypatch.delenv("AUTOBOT_VNC_CLIENT_PATH", raising=False)
    assert PortConfig().vnc_client_path == "/vnc.html"


def test_env_override_changes_the_path_and_the_ssot_urls(monkeypatch):
    monkeypatch.setenv("AUTOBOT_VNC_CLIENT_PATH", "/vnc_lite.html")
    port = PortConfig()
    assert port.vnc_client_path == "/vnc_lite.html"
    assert config.vnc_url.endswith(config.port.vnc_client_path)
    assert config.browser_vnc_url.endswith(config.port.vnc_client_path)


def test_the_proxy_reads_the_ssot_value():
    assert vnc_proxy.VNC_CLIENT_PATH == config.port.vnc_client_path


def test_client_fetch_and_status_probe_use_the_configured_path(monkeypatch):
    monkeypatch.setattr(vnc_proxy, "VNC_CLIENT_PATH", "/custom_client.html")
    user = {"username": "a"}
    fetched = _fetched_urls(lambda: vnc_proxy.get_vnc_client("browser", current_user=user))
    probed = _fetched_urls(lambda: vnc_proxy.get_vnc_status("browser", current_user=user))
    assert len(fetched) == 1 and fetched[0].endswith("/custom_client.html")
    assert len(probed) == 1 and probed[0].endswith("/custom_client.html")


def test_the_proxy_route_is_built_from_the_configured_path():
    paths = {getattr(route, "path", None) for route in vnc_proxy.router.routes}
    assert f"/{{vnc_type}}{vnc_proxy.VNC_CLIENT_PATH}" in paths


def test_vnc_proxy_has_no_vnc_html_literal():
    assert not re.search(r"vnc\.html", _PROXY_SOURCE), "use config.port.vnc_client_path"
