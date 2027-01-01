# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""HTTP Basic credentials go out as an ``Authorization`` header, not aiohttp's deprecated ``auth=`` (#22933).

The header holds the latin1 bytes that ``aiohttp.BasicAuth`` sent, so a non-ASCII password still works.
"""

import base64
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from integrations import cicd_integration, version_control_integration
from integrations.base import IntegrationConfig
from knowledge.connectors import nextcloud
from knowledge.connectors.models import ConnectorConfig

_USER, _PASSWORD = "user", "pässword"  # pragma: allowlist secret
_EXPECTED = "Basic " + base64.b64encode(f"{_USER}:{_PASSWORD}".encode("latin1")).decode("ascii")


class _Client:
    """Records what each request was given; every response is a 404."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    @asynccontextmanager
    async def tracked_request(self, method, url, **kwargs):
        self.calls.append(kwargs)
        yield SimpleNamespace(status=404, json=AsyncMock(return_value={}))

    async def get_json(self, url, **kwargs):
        self.calls.append(kwargs)
        return {}


def _sent(client: _Client) -> list[str]:
    assert client.calls and not any("auth" in call for call in client.calls)
    return [call["headers"]["Authorization"] for call in client.calls]


def _config(**fields) -> IntegrationConfig:
    return IntegrationConfig(name="n", provider="p", base_url="https://host.example.com", username=_USER, **fields)


@pytest.mark.asyncio
async def test_jenkins_sends_the_basic_header(monkeypatch):
    client = _Client()
    monkeypatch.setattr(cicd_integration, "get_http_client", lambda: client)
    jenkins = cicd_integration.JenkinsIntegration(_config(password=_PASSWORD))

    await jenkins.test_connection()
    await jenkins.execute_action("list_jobs", {})

    assert _sent(client) == [_EXPECTED, _EXPECTED]


@pytest.mark.asyncio
async def test_bitbucket_app_password_sends_the_basic_header(monkeypatch):
    client = _Client()
    monkeypatch.setattr(version_control_integration, "get_http_client", lambda: client)
    bitbucket = version_control_integration.BitbucketIntegration(_config(api_key=_PASSWORD))

    await bitbucket.test_connection()

    assert _sent(client) == [_EXPECTED]


def test_bitbucket_without_an_app_password_is_still_refused():
    with pytest.raises(ValueError, match="password"):
        version_control_integration.BitbucketIntegration(_config())


@pytest.mark.asyncio
async def test_nextcloud_sends_the_basic_header_on_every_request(monkeypatch):
    client = _Client()
    monkeypatch.setattr(nextcloud, "get_http_client", lambda: client)
    settings = {"nextcloud_url": "https://cloud.example.com", "username": _USER, "password": _PASSWORD}
    connector = nextcloud.NextcloudConnector(
        ConnectorConfig(connector_id="c", connector_type="nextcloud", name="n", config=settings)
    )

    await connector.test_connection()
    await connector.fetch_content("nextcloud:c:file:a.txt")
    await connector._discover_folder("/")

    assert _sent(client) == [_EXPECTED] * 3
