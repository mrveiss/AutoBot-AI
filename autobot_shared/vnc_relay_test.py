# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for the shared VNC relay core (#16299, #22144).

The byte-stream adapters are exercised against fake WebSocket doubles that emit messages across
artificial boundaries, proving read_exactly reassembles a multi-message handshake and that leftover()
surfaces exactly the bytes past the boundary. The relay itself is driven through both upstream adapters,
so the user backend (aiohttp) and the SLM backend (websockets) are covered by the one implementation.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest

from autobot_shared import vnc_relay
from autobot_shared.vnc_relay import (
    KIND_BINARY,
    KIND_TEXT,
    AiohttpUpstream,
    BrowserByteStream,
    UpstreamByteStream,
    UpstreamFrame,
    WebsocketsUpstream,
    authenticate_both_legs,
    forward_client_to_upstream,
    forward_upstream_to_client,
    relay_authenticated,
    websockify_url,
)
from autobot_shared.vnc_rfb_auth import (
    RFB_VERSION,
    SECURITY_TYPE_NONE,
    SECURITY_TYPE_VNC_AUTH,
    VncAuthError,
    encrypt_challenge,
)

_PASSWORD = b"topsecret"
_CHALLENGE = bytes(range(16))


def _aiohttp_msg(data: bytes) -> SimpleNamespace:
    return SimpleNamespace(type=aiohttp.WSMsgType.BINARY, data=data)


def _aiohttp_upstream(*messages: SimpleNamespace) -> tuple[AiohttpUpstream, MagicMock]:
    ws = MagicMock()
    ws.receive = AsyncMock(side_effect=list(messages))
    ws.send_bytes = AsyncMock()
    ws.send_str = AsyncMock()
    return AiohttpUpstream(ws), ws


def _server_script(leftover: bytes = b"") -> list[SimpleNamespace]:
    """What a genuine RFB 3.8 server sends: version, one security type, challenge, result."""
    return [
        _aiohttp_msg(RFB_VERSION),
        _aiohttp_msg(bytes([1, SECURITY_TYPE_VNC_AUTH])),
        _aiohttp_msg(_CHALLENGE),
        _aiohttp_msg((0).to_bytes(4, "big") + leftover),
    ]


def _browser(*messages: dict) -> MagicMock:
    ws = MagicMock()
    ws.receive = AsyncMock(side_effect=list(messages))
    ws.send_bytes = AsyncMock()
    ws.send_text = AsyncMock()
    return ws


@pytest.mark.parametrize(
    ("endpoint", "ws"),
    [("https://h:6080", "wss://h:6080/websockify"), ("http://h:6080", "ws://h:6080/websockify")],
)
def test_websockify_url_follows_the_endpoint_scheme(endpoint, ws):
    assert websockify_url(endpoint) == ws


@pytest.mark.asyncio
async def test_upstream_stream_reassembles_reads_split_across_messages():
    """read_exactly(16) works when the 16 bytes arrive as three WS frames (5, 5, 7 bytes) -- RFB message
    boundaries don't align with WS frame boundaries."""
    upstream, _ = _aiohttp_upstream(_aiohttp_msg(b"hello"), _aiohttp_msg(b"-reas"), _aiohttp_msg(b"semblyZ"))
    stream = UpstreamByteStream(upstream)

    assert await stream.read_exactly(16) == b"hello-reassembly"
    assert stream.leftover() == b"Z", "the 16th byte's frame carried one extra byte that must not be lost"


@pytest.mark.asyncio
async def test_upstream_stream_raises_on_server_close_mid_handshake():
    upstream, _ = _aiohttp_upstream(SimpleNamespace(type=aiohttp.WSMsgType.CLOSED, data=None))

    with pytest.raises(VncAuthError, match="closed the connection"):
        await UpstreamByteStream(upstream).read_exactly(16)


@pytest.mark.asyncio
async def test_browser_stream_reassembles_reads_split_across_messages():
    stream = BrowserByteStream(_browser({"bytes": b"RFB 003."}, {"bytes": b"008\nEXTRA"}))

    assert await stream.read_exactly(12) == RFB_VERSION
    assert stream.leftover() == b"EXTRA"


@pytest.mark.asyncio
async def test_aiohttp_error_frame_ends_the_stream():
    ws = MagicMock()
    ws.receive = AsyncMock(return_value=SimpleNamespace(type=aiohttp.WSMsgType.ERROR, data=None))
    ws.exception = MagicMock(return_value=RuntimeError("boom"))

    assert await AiohttpUpstream(ws).receive() is None


@pytest.mark.asyncio
async def test_websockets_upstream_maps_str_and_bytes_and_close():
    from websockets.exceptions import ConnectionClosedOK

    conn = MagicMock()
    conn.recv = AsyncMock(side_effect=[b"\x01", "hi", ConnectionClosedOK(None, None)])
    conn.send = AsyncMock()
    upstream = WebsocketsUpstream(conn)

    assert await upstream.receive() == UpstreamFrame(KIND_BINARY, b"\x01")
    assert await upstream.receive() == UpstreamFrame(KIND_TEXT, "hi")
    assert await upstream.receive() is None
    await upstream.send_bytes(b"b")
    await upstream.send_str("s")
    assert [c.args[0] for c in conn.send.await_args_list] == [b"b", "s"]


@pytest.mark.asyncio
async def test_authenticate_both_legs_runs_the_full_handshake_and_surfaces_leftovers():
    """Through the real adapters and handshake functions: a scripted RFB 3.8 server and a noVNC-shaped
    browser, each with one extra byte past its last handshake message."""
    upstream, vnc_ws = _aiohttp_upstream(*_server_script(leftover=b"X"))
    browser = _browser({"bytes": RFB_VERSION}, {"bytes": bytes([SECURITY_TYPE_NONE]) + b"Y"})

    vnc_leftover, browser_leftover = await authenticate_both_legs(upstream, browser, _PASSWORD)

    assert (vnc_leftover, browser_leftover) == (b"X", b"Y")
    sent_to_vnc = [c.args[0] for c in vnc_ws.send_bytes.await_args_list]
    assert sent_to_vnc == [RFB_VERSION, bytes([SECURITY_TYPE_VNC_AUTH]), encrypt_challenge(_PASSWORD, _CHALLENGE)]
    sent_to_browser = [c.args[0] for c in browser.send_bytes.await_args_list]
    assert sent_to_browser == [RFB_VERSION, bytes([1, SECURITY_TYPE_NONE]), (0).to_bytes(4, "big")]


@pytest.mark.asyncio
async def test_relay_answers_the_challenge_with_the_injected_password_and_forwards_leftovers():
    closed = SimpleNamespace(type=aiohttp.WSMsgType.CLOSED)
    upstream, vnc_ws = _aiohttp_upstream(*_server_script(leftover=b"X"), closed)
    browser = _browser(
        {"bytes": RFB_VERSION},
        {"bytes": bytes([SECURITY_TYPE_NONE]) + b"Y"},
        {"type": "websocket.disconnect"},
    )
    get_password = AsyncMock(return_value=_PASSWORD)

    await relay_authenticated(browser, upstream, "desktop", get_password)

    get_password.assert_awaited_once_with()
    assert vnc_ws.send_bytes.await_args_list[2].args[0] == encrypt_challenge(_PASSWORD, _CHALLENGE)
    assert vnc_ws.send_bytes.await_args_list[-1].args[0] == b"Y", "browser leftover reaches the VNC server"
    assert browser.send_bytes.await_args_list[-1].args[0] == b"X", "VNC leftover reaches the browser"


@pytest.mark.asyncio
async def test_relay_never_relays_when_the_password_lookup_fails():
    upstream, vnc_ws = _aiohttp_upstream()
    browser = _browser()

    with pytest.raises(VncAuthError):
        await relay_authenticated(browser, upstream, "desktop", AsyncMock(side_effect=VncAuthError("none")))

    browser.receive.assert_not_awaited()
    vnc_ws.send_bytes.assert_not_awaited()


@pytest.mark.asyncio
async def test_forwarders_pass_bytes_and_text_in_both_directions_and_stop_on_close():
    upstream, vnc_ws = _aiohttp_upstream(
        _aiohttp_msg(b"frame"),
        SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data="t"),
        SimpleNamespace(type=aiohttp.WSMsgType.CLOSED),
    )
    browser = _browser({"bytes": b"key"}, {"text": "txt"}, {"type": "websocket.disconnect"})

    await forward_client_to_upstream(browser, upstream, "desktop")
    await forward_upstream_to_client(browser, upstream, "desktop")

    vnc_ws.send_bytes.assert_awaited_once_with(b"key")
    vnc_ws.send_str.assert_awaited_once_with("txt")
    browser.send_bytes.assert_awaited_once_with(b"frame")
    browser.send_text.assert_awaited_once_with("t")


@pytest.mark.asyncio
async def test_a_silent_browser_times_out_the_handshake_as_a_vnc_auth_error(monkeypatch):
    """A browser that never answers the RFB version must not hold the session open: the bounded handshake
    raises VncAuthError, so every caller closes it as it closes any failed handshake."""
    monkeypatch.setattr(vnc_relay, "VNC_RELAY_HANDSHAKE_TIMEOUT_S", 0.05)
    upstream, _ = _aiohttp_upstream(*_server_script())
    browser = _browser()

    async def never(*_args, **_kwargs):
        await asyncio.sleep(3600)

    browser.receive = AsyncMock(side_effect=never)

    with pytest.raises(VncAuthError, match="timed out"):
        await relay_authenticated(browser, upstream, "desktop", AsyncMock(return_value=_PASSWORD))


@pytest.mark.asyncio
async def test_a_silent_vnc_server_times_out_before_the_relay_starts(monkeypatch):
    monkeypatch.setattr(vnc_relay, "VNC_RELAY_HANDSHAKE_TIMEOUT_S", 0.05)
    upstream, vnc_ws = _aiohttp_upstream()

    async def never(*_args, **_kwargs):
        await asyncio.sleep(3600)

    vnc_ws.receive = AsyncMock(side_effect=never)
    browser = _browser()

    with pytest.raises(VncAuthError, match="timed out"):
        await relay_authenticated(browser, upstream, "desktop", AsyncMock(return_value=_PASSWORD))

    browser.send_bytes.assert_not_awaited()


def test_the_handshake_timeout_defaults_to_15_seconds_and_is_env_backed():
    assert vnc_relay.VNC_RELAY_HANDSHAKE_TIMEOUT_S == 15


@pytest.mark.asyncio
async def test_the_relay_ends_and_cancels_the_quiet_direction_when_the_browser_leaves():
    upstream, vnc_ws = _aiohttp_upstream()
    cancelled = asyncio.Event()

    async def quiet(*_args, **_kwargs):
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    vnc_ws.receive = AsyncMock(side_effect=quiet)
    browser = _browser({"type": "websocket.disconnect"})

    await asyncio.wait_for(vnc_relay._relay_until_either_side_ends(browser, upstream, "desktop"), timeout=2)

    assert cancelled.is_set()


@pytest.mark.asyncio
async def test_the_relay_ends_and_cancels_the_quiet_direction_when_the_upstream_leaves():
    upstream, _ = _aiohttp_upstream(SimpleNamespace(type=aiohttp.WSMsgType.CLOSED, data=None))
    cancelled = asyncio.Event()

    async def quiet(*_args, **_kwargs):
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    browser = _browser()
    browser.receive = AsyncMock(side_effect=quiet)

    await asyncio.wait_for(vnc_relay._relay_until_either_side_ends(browser, upstream, "desktop"), timeout=2)

    assert cancelled.is_set()


def test_the_handshake_timeout_is_clamped_to_its_registered_range(monkeypatch):
    from autobot_shared.env_utils import env_registered

    name = "AUTOBOT_VNC_RELAY_HANDSHAKE_TIMEOUT_S"
    monkeypatch.setenv(name, "0")
    assert env_registered(name) == 1
    monkeypatch.setenv(name, "99999")
    assert env_registered(name) == 300
