# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""A marketplace catalog that arrives in several pieces is read whole; one over the limit is refused (#24260)."""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from api import marketplace_sources
from autobot_shared.testkit.http_responses import streamed_content


def _serve(monkeypatch, *pieces: bytes) -> None:
    response = SimpleNamespace(status=200, headers={}, content=streamed_content(*pieces))

    @asynccontextmanager
    async def _get(url, **kwargs):
        yield response

    @asynccontextmanager
    async def _session(*args, **kwargs):
        yield SimpleNamespace(get=_get)

    monkeypatch.setattr(marketplace_sources, "_validate_url_scheme", lambda url: None)
    monkeypatch.setattr(marketplace_sources, "assert_public_egress", AsyncMock())
    monkeypatch.setattr(marketplace_sources, "resolve_safe_ip_async", AsyncMock(return_value="93.184.216.34"))
    monkeypatch.setattr(marketplace_sources.aiohttp, "TCPConnector", lambda **kwargs: None)
    monkeypatch.setattr(marketplace_sources.aiohttp, "ClientSession", _session)
    monkeypatch.setattr(marketplace_sources, "_parse_catalog", lambda body: body)


@pytest.mark.asyncio
async def test_a_catalog_in_several_pieces_is_read_whole(monkeypatch) -> None:
    _serve(monkeypatch, b'{"plugins": ', b"[]}")
    assert await marketplace_sources._fetch_catalog_document("https://catalog.example.com/c") == b'{"plugins": []}'


@pytest.mark.asyncio
async def test_a_catalog_that_passes_the_limit_in_a_later_piece_is_refused(monkeypatch) -> None:
    monkeypatch.setattr(marketplace_sources, "_MAX_CATALOG_BYTES", 8)
    _serve(monkeypatch, b"12345", b"6789")
    with pytest.raises(HTTPException) as refused:
        await marketplace_sources._fetch_catalog_document("https://catalog.example.com/c")
    assert refused.value.status_code == 400
