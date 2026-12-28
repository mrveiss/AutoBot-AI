# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The VNC relay core both backends share (#16299, #22144).

One implementation of "answer the real VNC server's password challenge server-side, offer the
browser security-type None, then relay bytes": the user backend (``api/vnc_proxy.py``) and the SLM
backend (``api/vnc_proxy.py`` there) both import it, so the RFB handshake bridge and the two
forwarders exist once.

What differs per backend is injected, never imported here:

- the upstream socket: a :class:`UpstreamChannel` (:class:`AiohttpUpstream` for an aiohttp client
  websocket, :class:`WebsocketsUpstream` for a ``websockets`` connection);
- the password: an async ``get_password`` callable (the user backend reads its secrets vault, the
  SLM decrypts the credential row);
- observation (the user backend's MCP ``record_observation``) stays with the caller: its events
  bracket the upstream connect, which happens before and after this module runs.
"""

from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable, NamedTuple, Protocol

import aiohttp
from fastapi import WebSocket, WebSocketDisconnect

from autobot_shared.client_disconnect import PEER_CLOSED_ERRORS, log_client_disconnect
from autobot_shared.env_utils import env_registered, env_str
from autobot_shared.logging_manager import get_logger
from autobot_shared.vnc_rfb_auth import VncAuthError, authenticate_as_client, offer_no_auth_as_server

logger = get_logger(__name__)

# websockify runs --ssl-only (#22144): every probe of it is https, and its WebSocket is wss.
VNC_UPSTREAM_SCHEME = env_str("AUTOBOT_VNC_UPSTREAM_SCHEME", "https")

#: Seconds both RFB handshakes (VNC server leg and browser leg) may take before the session is refused (#22144).
VNC_RELAY_HANDSHAKE_TIMEOUT_S = env_registered("AUTOBOT_VNC_RELAY_HANDSHAKE_TIMEOUT_S")

#: noVNC endpoint scheme -> the websocket scheme of its ``/websockify`` path.
VNC_WS_SCHEMES = {"https": "wss", "http": "ws"}

KIND_BINARY = "binary"
KIND_TEXT = "text"
KIND_OTHER = "other"  # a frame that carries no RFB data (ping/pong/continuation): skipped everywhere


def websockify_url(endpoint: str) -> str:
    """The wss:// (or ws://) websockify URL for an http(s) noVNC endpoint."""
    scheme, _, rest = endpoint.partition("://")
    return f"{VNC_WS_SCHEMES[scheme]}://{rest}/websockify"


class UpstreamFrame(NamedTuple):
    """One message from the VNC server: its kind and payload."""

    kind: str
    data: bytes | str


class UpstreamChannel(Protocol):
    """The websocket to the real VNC server, whichever client library opened it."""

    async def receive(self) -> UpstreamFrame | None:
        """The next frame, or ``None`` once the server closed or the socket errored."""
        ...

    async def send_bytes(self, data: bytes) -> None: ...

    async def send_str(self, data: str) -> None: ...


class AiohttpUpstream:
    """An aiohttp ``ClientWebSocketResponse`` as an :class:`UpstreamChannel`."""

    _CLOSED = (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.CLOSED)

    def __init__(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        self._ws = ws

    async def receive(self) -> UpstreamFrame | None:
        msg = await self._ws.receive()
        if msg.type == aiohttp.WSMsgType.BINARY:
            return UpstreamFrame(KIND_BINARY, msg.data)
        if msg.type == aiohttp.WSMsgType.TEXT:
            return UpstreamFrame(KIND_TEXT, msg.data)
        if msg.type == aiohttp.WSMsgType.ERROR:
            logger.error("VNC WebSocket error: %s", self._ws.exception())
            return None
        if msg.type in self._CLOSED:
            return None
        return UpstreamFrame(KIND_OTHER, b"")

    async def send_bytes(self, data: bytes) -> None:
        await self._ws.send_bytes(data)

    async def send_str(self, data: str) -> None:
        await self._ws.send_str(data)


class WebsocketsUpstream:
    """A ``websockets`` client connection as an :class:`UpstreamChannel`."""

    def __init__(self, conn: Any) -> None:
        self._conn = conn

    async def receive(self) -> UpstreamFrame | None:
        from websockets.exceptions import ConnectionClosed  # noqa: PLC0415 -- only the SLM installs it by name

        try:
            data = await self._conn.recv()
        except ConnectionClosed:
            return None
        return UpstreamFrame(KIND_TEXT if isinstance(data, str) else KIND_BINARY, data)

    async def send_bytes(self, data: bytes) -> None:
        await self._conn.send(data)

    async def send_str(self, data: str) -> None:
        await self._conn.send(data)


class UpstreamByteStream:
    """Adapts an :class:`UpstreamChannel` to the ByteReader/ByteWriter protocol ``vnc_rfb_auth`` expects,
    buffering partial WS messages so RFB's byte-oriented handshake reads message-boundary-agnostic."""

    def __init__(self, upstream: UpstreamChannel) -> None:
        self._up = upstream
        self._buf = b""

    async def read_exactly(self, n: int) -> bytes:
        while len(self._buf) < n:
            frame = await self._up.receive()
            if frame is None:
                raise VncAuthError("VNC server closed the connection during the handshake")
            if frame.kind == KIND_BINARY and isinstance(frame.data, bytes):
                self._buf += frame.data
            # TEXT and other frames are not part of the RFB binary handshake; ignored.
        chunk, self._buf = self._buf[:n], self._buf[n:]
        return chunk

    async def write(self, data: bytes) -> None:
        await self._up.send_bytes(data)

    def leftover(self) -> bytes:
        """Bytes already read past the handshake boundary; the caller must forward them first."""
        return self._buf


class BrowserByteStream:
    """Same adapter, for FastAPI's WebSocket (the browser leg)."""

    def __init__(self, ws: WebSocket) -> None:
        self._ws = ws
        self._buf = b""

    async def read_exactly(self, n: int) -> bytes:
        while len(self._buf) < n:
            try:
                data = await self._ws.receive()
            except WebSocketDisconnect as exc:
                raise VncAuthError("browser disconnected during the handshake") from exc
            if "bytes" in data:
                self._buf += data["bytes"]
            elif data.get("type") == "websocket.disconnect":
                raise VncAuthError("browser disconnected during the handshake")
            # TEXT frames are not part of the RFB binary handshake; ignored.
        chunk, self._buf = self._buf[:n], self._buf[n:]
        return chunk

    async def write(self, data: bytes) -> None:
        await self._ws.send_bytes(data)

    def leftover(self) -> bytes:
        return self._buf


async def authenticate_both_legs(
    upstream: UpstreamChannel, websocket: WebSocket, password: bytes
) -> tuple[bytes, bytes]:
    """Run the RFB handshake on both legs. Returns (upstream_leftover, browser_leftover): bytes already
    consumed off each WebSocket past the handshake boundary, which the plain byte-relay must forward
    first -- losing them would corrupt the start of the framebuffer protocol."""
    server_stream = UpstreamByteStream(upstream)
    browser_stream = BrowserByteStream(websocket)
    await authenticate_as_client(server_stream, server_stream, password)
    await offer_no_auth_as_server(browser_stream, browser_stream)
    return server_stream.leftover(), browser_stream.leftover()


async def _send_client_data(data: dict, upstream: UpstreamChannel, label: str) -> bool:
    """Send one browser message to the VNC server. False when the browser disconnected."""
    if "bytes" in data:
        await upstream.send_bytes(data["bytes"])
        logger.debug("[%s] Frontend → VNC: %s bytes", label, len(data["bytes"]))
        return True
    if "text" in data:
        await upstream.send_str(data["text"])
        logger.debug("[%s] Frontend → VNC: %s", label, data["text"])
        return True
    return data.get("type") != "websocket.disconnect"


async def forward_client_to_upstream(websocket: WebSocket, upstream: UpstreamChannel, label: str) -> None:
    """Forward messages from the browser to the VNC server until either side closes."""
    try:
        while True:
            data = await websocket.receive()
            if not await _send_client_data(data, upstream, label):
                break
    except PEER_CLOSED_ERRORS as disconnect:
        log_client_disconnect(logger, disconnect, "forward_client_to_upstream")
    except Exception as e:
        logger.error("[%s] Error forwarding to VNC: %s", label, e)


async def _send_frame_to_client(frame: UpstreamFrame, websocket: WebSocket, label: str) -> None:
    if frame.kind == KIND_BINARY and isinstance(frame.data, bytes):
        await websocket.send_bytes(frame.data)
        logger.debug("[%s] VNC → Frontend: %s bytes", label, len(frame.data))
    elif frame.kind == KIND_TEXT and isinstance(frame.data, str):
        await websocket.send_text(frame.data)
        logger.debug("[%s] VNC → Frontend: %s", label, frame.data)


async def forward_upstream_to_client(websocket: WebSocket, upstream: UpstreamChannel, label: str) -> None:
    """Forward messages from the VNC server to the browser until either side closes."""
    try:
        while (frame := await upstream.receive()) is not None:
            await _send_frame_to_client(frame, websocket, label)
    except Exception as e:
        logger.error("[%s] Error forwarding from VNC: %s", label, e)


async def _handshake_within_timeout(
    upstream: UpstreamChannel, websocket: WebSocket, password: bytes
) -> tuple[bytes, bytes]:
    """``authenticate_both_legs`` bounded by ``VNC_RELAY_HANDSHAKE_TIMEOUT_S``: a peer that goes quiet mid-handshake
    must not hold the session (and its upstream connection) open forever. A timeout is a ``VncAuthError``, so
    every caller refuses it exactly as it refuses a failed handshake."""
    try:
        return await asyncio.wait_for(
            authenticate_both_legs(upstream, websocket, password), timeout=VNC_RELAY_HANDSHAKE_TIMEOUT_S
        )
    except asyncio.TimeoutError as exc:
        raise VncAuthError(f"RFB handshake timed out after {VNC_RELAY_HANDSHAKE_TIMEOUT_S}s") from exc


async def relay_authenticated(
    websocket: WebSocket,
    upstream: UpstreamChannel,
    label: str,
    get_password: Callable[[], Awaitable[bytes]],
) -> None:
    """Answer the real VNC server's password challenge server-side, offer the browser security-type
    "None", then hand off to the plain byte relay (#16299: the browser never sees the password).

    *get_password* is the injected lookup. Raises VncAuthError (or whatever *get_password* raises) on any
    failure -- never falls back to an unauthenticated or partially-authenticated connection.
    """
    password = await get_password()
    upstream_leftover, browser_leftover = await _handshake_within_timeout(upstream, websocket, password)
    # Bytes read past the handshake boundary on either leg belong to the framebuffer protocol the plain
    # relay is about to take over: send them on before its own receive loop starts, or they are lost.
    if upstream_leftover:
        await websocket.send_bytes(upstream_leftover)
    if browser_leftover:
        await upstream.send_bytes(browser_leftover)
    await _relay_until_either_side_ends(websocket, upstream, label)


async def _relay_until_either_side_ends(websocket: WebSocket, upstream: UpstreamChannel, label: str) -> None:
    """Run both forwarders; when one direction ends, cancel and await the other so a quiet peer cannot keep the
    session (and its upstream connection) open after the other side has gone."""
    tasks = [
        asyncio.ensure_future(forward_client_to_upstream(websocket, upstream, label)),
        asyncio.ensure_future(forward_upstream_to_client(websocket, upstream, label)),
    ]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
