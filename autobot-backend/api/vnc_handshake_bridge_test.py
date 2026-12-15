# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for api.vnc_handshake_bridge (#16299).

get_vnc_password must fail closed -- a missing secret refuses the
connection, never falls back to no auth. The WS-byte-stream adapters and
the two-leg handshake moved to autobot_shared.vnc_relay (#22144) and are
tested in autobot_shared/vnc_relay_test.py.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from api.vnc_handshake_bridge import get_vnc_password
from autobot_shared.vnc_rfb_auth import VncAuthError


class _FakeSecret:
    def __init__(self, name: str, id_: str) -> None:
        self.name = name
        self.id = id_


def _mock_session_factory():
    """A get_async_session_factory() double whose `async with factory() as
    session` yields a MagicMock session -- session itself is never touched
    by service_list/service_read once the coordinator is mocked."""
    session = MagicMock()
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=session)
    cm.__aexit__ = AsyncMock(return_value=False)
    return MagicMock(return_value=cm)


@pytest.mark.asyncio
async def test_get_vnc_password_fails_closed_when_no_secret_is_registered():
    """#16299 review requirement: a missing secret must refuse the
    connection, never silently proceed as if no password were needed."""
    with (
        patch("api.envelope_secrets.get_coordinator") as mock_get_coordinator,
        patch("user_management.database.get_async_session_factory", new=_mock_session_factory()),
    ):
        mock_get_coordinator.return_value.service_list = AsyncMock(return_value=[])
        with pytest.raises(VncAuthError, match="no VNC password registered"):
            await get_vnc_password("desktop")


@pytest.mark.asyncio
async def test_get_vnc_password_returns_the_matching_secret_plaintext():
    with (
        patch("api.envelope_secrets.get_coordinator") as mock_get_coordinator,
        patch("user_management.database.get_async_session_factory", new=_mock_session_factory()),
    ):
        coordinator = mock_get_coordinator.return_value
        coordinator.service_list = AsyncMock(
            return_value=[_FakeSecret("vnc-password-browser", "id-1"), _FakeSecret("vnc-password-desktop", "id-2")]
        )
        coordinator.service_read = AsyncMock(return_value=b"the-real-password")

        result = await get_vnc_password("desktop")

    assert result == b"the-real-password"
    read_kwargs = coordinator.service_read.await_args.kwargs
    assert read_kwargs["secret_id"] == "id-2", "must read the desktop-named secret, not the first one found"


@pytest.mark.asyncio
async def test_get_vnc_password_error_never_contains_a_secret_value():
    """Even the failure path must not leak anything secret-shaped -- there is
    no value to leak here (nothing was ever read), but pin the message
    shape so a future refactor can't accidentally start interpolating one."""
    with (
        patch("api.envelope_secrets.get_coordinator") as mock_get_coordinator,
        patch("user_management.database.get_async_session_factory", new=_mock_session_factory()),
    ):
        mock_get_coordinator.return_value.service_list = AsyncMock(return_value=[])
        with pytest.raises(VncAuthError) as excinfo:
            await get_vnc_password("browser")

    assert str(excinfo.value) == "no VNC password registered for vnc_type='browser' in the secrets vault"
