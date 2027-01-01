# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``get_session()`` that meets ``close()`` answers with the closed error, never a bare assert (#22597)."""

import asyncio

import pytest

from autobot_shared.http_client_manager import HTTPClientManager


@pytest.mark.asyncio
async def test_a_close_between_the_setup_and_the_caller_resuming_says_closed(monkeypatch):
    monkeypatch.setattr(HTTPClientManager, "_instance", None)
    monkeypatch.setattr(HTTPClientManager, "_lock", asyncio.Lock())
    manager = HTTPClientManager()

    async def _open_then_close() -> None:
        """The order the race produces: the session is open, and cleared again before the caller runs."""
        await HTTPClientManager._open_session(manager)
        await manager.close()

    monkeypatch.setattr(manager, "_open_session", _open_then_close)

    with pytest.raises(RuntimeError, match="has been closed"):
        await manager.get_session()
