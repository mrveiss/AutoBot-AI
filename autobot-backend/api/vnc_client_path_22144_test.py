# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#22144 AC2: the noVNC client page path is one SSOT value, not a literal in the VNC proxy."""

import asyncio
import importlib
import re
from pathlib import Path
from unittest.mock import patch

import pytest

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
    assert PortConfig(_env_file=None).vnc_client_path == "/vnc.html"


def test_a_value_without_its_leading_slash_is_normalised(monkeypatch):
    monkeypatch.setenv("AUTOBOT_VNC_CLIENT_PATH", "vnc_lite.html")
    assert PortConfig(_env_file=None).vnc_client_path == "/vnc_lite.html"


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


@pytest.fixture
def reloaded_proxy(monkeypatch):
    """vnc_proxy re-imported under an overridden SSOT path; the module is restored afterwards."""
    monkeypatch.setattr(config.port, "vnc_client_path", "/vnc_lite.html")
    try:
        yield importlib.reload(vnc_proxy)
    finally:
        monkeypatch.undo()
        importlib.reload(vnc_proxy)


def test_the_proxy_route_stays_literal_while_the_upstream_follows_config(reloaded_proxy):
    """The route is AutoBot's public URL and must stay readable by the static route guards (#20512)."""
    paths = {getattr(route, "path", None) for route in reloaded_proxy.router.routes}
    assert "/{vnc_type}/vnc.html" in paths
    assert reloaded_proxy.VNC_CLIENT_PATH == "/vnc_lite.html"


def test_research_browser_strips_the_configured_page_name():
    from api.research_browser import _vnc_base_url

    assert _vnc_base_url("http://h:6080/vnc.html", "/vnc.html") == "http://h:6080/"
    assert _vnc_base_url("http://h:6080/vnc_lite.html", "/vnc_lite.html") == "http://h:6080/"


def test_service_urls_follow_the_configured_path(monkeypatch):
    from autobot_shared.network_constants import ServiceURLs

    monkeypatch.setattr(config.port, "vnc_client_path", "/vnc_lite.html")
    assert ServiceURLs.VNC_DESKTOP.endswith("/vnc_lite.html") and ServiceURLs.VNC_LOCAL.endswith("/vnc_lite.html")


def test_vnc_proxy_names_vnc_html_only_in_its_route():
    """Outside the literal route path (and its comment), the page name comes from config.port.vnc_client_path."""
    lines = [ln.lstrip() for ln in _PROXY_SOURCE.splitlines() if re.search(r"vnc\.html", ln)]
    assert [ln for ln in lines if not ln.startswith(("@router.get(", "#"))] == []
    assert sum(ln.startswith("@router.get(") for ln in lines) == 1
