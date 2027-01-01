# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A hop that is cancelled while it waits closes its session (#18745)."""

from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest

from autobot_shared.security.ssrf_guard import pinned_request_with_redirects


@pytest.mark.asyncio
async def test_a_cancelled_hop_closes_its_session() -> None:
    asked = asyncio.Event()
    closed = []

    class _SilentSession:
        def __init__(self, *_args, **kwargs):
            self._connector = kwargs.get("connector")

        async def request(self, *_args, **_kwargs):
            asked.set()
            await asyncio.Event().wait()

        async def close(self):
            closed.append(True)
            await self._connector.close()

    async def fetch() -> None:
        async with pinned_request_with_redirects("GET", "https://real.example.com/x"):
            pass

    public = [(2, 1, 6, "", ("93.184.216.34", 0))]
    with (
        patch("autobot_shared.url_safety.socket.getaddrinfo", return_value=public),
        patch("aiohttp.ClientSession", _SilentSession),
    ):
        task = asyncio.create_task(fetch())
        await asked.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert closed == [True]
