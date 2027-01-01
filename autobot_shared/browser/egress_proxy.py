# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Loopback forward proxy every AutoBot browser connects through (#16562).

A check made before navigation says nothing about redirects, sub-resources, frames, scripts, WebSockets or a
second name lookup. This proxy is where the browser's connections are actually opened, so each one is judged
here: the name is resolved once by ``url_safety.resolve_egress_addresses`` and only those addresses are dialled.
It holds no address rules of its own. HTTPS and WebSocket arrive as ``CONNECT``; plain HTTP arrives in
absolute form and is carried one request per connection, so every request is judged.

The listen address is loopback only. A *public* listener reaches public addresses only; an *internal* one reaches
loopback and private addresses only, for the operator's own pages. Only the backend decides which of the two a
browser context is given.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import sys
from dataclasses import dataclass
from typing import Awaitable, Callable
from urllib.parse import urlsplit

from autobot_shared.logging_manager import get_logger, setup_logging
from autobot_shared.service_url import service_url
from autobot_shared.url_safety import resolve_egress_addresses

logger = get_logger(__name__)

#: A response carrying this header was written by the proxy, not by a site.
GUARD_HEADER = "x-autobot-egress-guard"
#: Prefix of the one stdout line that tells a supervising process which ports were bound.
PORTS_MARKER = "AUTOBOT_EGRESS_PROXY_PORTS "
LISTEN_HOST = "127.0.0.1"

_HEAD_LIMIT = 64 * 1024
_CHUNK = 64 * 1024
_HEAD_TIMEOUT_S = 120.0
_CONNECT_TIMEOUT_S = 10.0
_RESOLVE_TIMEOUT_S = 5.0
#: Lookup and all connect attempts of one request together; a caller that waits less says so in the header.
_ANSWER_TIMEOUT_S = 30.0
ANSWER_WITHIN_HEADER = "x-autobot-egress-answer-within"
_HOP_HEADERS = frozenset({"connection", "proxy-connection", "proxy-authorization", "keep-alive", ANSWER_WITHIN_HEADER})
_REASONS = {400: "Bad Request", 403: "Forbidden", 502: "Bad Gateway"}

Streams = tuple[asyncio.StreamReader, asyncio.StreamWriter]
Dialer = Callable[[str, int], Awaitable[Streams]]


@dataclass(frozen=True)
class _Request:
    method: str
    host: str
    port: int
    head: bytes  # what is sent upstream; empty for CONNECT
    body_length: int
    chunked: bool
    upgrade: bool
    answer_within: float = _ANSWER_TIMEOUT_S


def _split_head(raw: bytes) -> tuple[str, list[tuple[str, str]]]:
    lines = raw.decode("iso-8859-1").split("\r\n")
    headers = [(name, value.strip()) for name, sep, value in (ln.partition(":") for ln in lines[1:]) if sep]
    return lines[0], headers


def _join_head(first: str, headers: list[tuple[str, str]]) -> bytes:
    text = "".join(f"{name}: {value}\r\n" for name, value in headers)
    return f"{first}\r\n{text}\r\n".encode("iso-8859-1")


def _answer_limit(headers: list[tuple[str, str]]) -> float:
    """The caller's stated wait in seconds, never above the proxy's own limit."""
    for name, value in headers:
        if name.lower() == ANSWER_WITHIN_HEADER:
            stated = float(value)
            if stated > 0:
                return min(stated, _ANSWER_TIMEOUT_S)
    return _ANSWER_TIMEOUT_S


def _connect_request(target: str, headers: list[tuple[str, str]]) -> _Request:
    parts = urlsplit(f"//{target}")
    if not parts.hostname or parts.port is None:
        raise ValueError("CONNECT needs host:port")
    within = _answer_limit(headers)
    return _Request("CONNECT", parts.hostname, parts.port, b"", 0, False, False, within)


def _parse_request(raw: bytes) -> _Request:
    """The destination and the upstream head of one proxy request; ``ValueError`` when it is not one."""
    first, headers = _split_head(raw)
    method, target, version = first.split(" ", 2)
    if method.upper() == "CONNECT":
        return _connect_request(target, headers)
    parts = urlsplit(target)
    if parts.scheme not in ("http", "ws") or not parts.hostname:
        raise ValueError("only absolute http requests are proxied")
    named = {name.lower(): value for name, value in headers}
    upgrade = "upgrade" in named
    kept = [(n, v) for n, v in headers if n.lower() not in _HOP_HEADERS and n.lower() != "host"]
    kept = [("Host", parts.netloc.rsplit("@", 1)[-1]), *kept, ("Connection", "Upgrade" if upgrade else "close")]
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    chunked = "chunked" in named.get("transfer-encoding", "").lower()
    length = 0 if chunked else int(named.get("content-length", "0"))
    head = _join_head(f"{method} {path} {version}", kept)
    return _Request(method, parts.hostname, parts.port or 80, head, length, chunked, upgrade)


async def _copy_exactly(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, length: int) -> None:
    while length > 0:
        data = await reader.read(min(length, _CHUNK))
        if not data:
            raise ConnectionError("body ended early")
        writer.write(data)
        await writer.drain()
        length -= len(data)


async def _copy_chunked(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    while True:
        line = await reader.readuntil(b"\r\n")
        writer.write(line)
        size = int(line.split(b";", 1)[0].strip(), 16)
        if size == 0:
            break
        await _copy_exactly(reader, writer, size + 2)
    while line != b"\r\n":  # trailers, then the blank line
        line = await reader.readuntil(b"\r\n")
        writer.write(line)
    await writer.drain()


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    while data := await reader.read(_CHUNK):
        writer.write(data)
        await writer.drain()


async def _first_done(*coroutines) -> None:
    """Run until one side ends, then stop the others; nothing outlives the connection."""
    tasks = [asyncio.ensure_future(c) for c in coroutines]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _send_request_body(client: Streams, upstream: Streams, request: _Request) -> None:
    """Send the one request's body, then wait for the browser to hang up; a second request is never forwarded."""
    if request.chunked:
        await _copy_chunked(client[0], upstream[1])
    else:
        await _copy_exactly(client[0], upstream[1], request.body_length)
    while await client[0].read(_CHUNK):
        pass


async def _send_response(upstream: Streams, client: Streams) -> None:
    """Relay the response with ``Connection: close``, so the browser asks again on a new, judged connection."""
    status = "100"
    while status.startswith("1"):
        first, headers = _split_head(await upstream[0].readuntil(b"\r\n\r\n"))
        status = first.split(" ", 2)[1]
        kept = [(n, v) for n, v in headers if n.lower() not in _HOP_HEADERS and n.lower() != GUARD_HEADER]
        if not status.startswith("1"):
            kept.append(("Connection", "close"))
        client[1].write(_join_head(first, kept))
        await client[1].drain()
    await _pipe(upstream[0], client[1])


async def _reply(writer: asyncio.StreamWriter, status: int) -> None:
    body = b"Refused or unreachable through the AutoBot browser egress guard.\n"
    headers = [
        ("Content-Type", "text/plain; charset=utf-8"),
        ("Content-Length", str(len(body))),
        (GUARD_HEADER, "refused" if status == 403 else "error"),
        ("Connection", "close"),
    ]
    writer.write(_join_head(f"HTTP/1.1 {status} {_REASONS[status]}", headers) + body)
    await writer.drain()


class EgressProxy:
    """One loopback listener applying one mode of the browser egress policy."""

    def __init__(self, *, internal: bool = False, resolve=None, dial: Dialer | None = None) -> None:
        self.internal = internal
        self._resolve = resolve
        self._dial = dial or asyncio.open_connection
        self._server: asyncio.base_events.Server | None = None
        self._connections: set[asyncio.Task] = set()

    @property
    def port(self) -> int:
        if self._server is None:
            raise RuntimeError("egress proxy is not running")
        return self._server.sockets[0].getsockname()[1]

    @property
    def url(self) -> str:
        return service_url(LISTEN_HOST, self.port)

    async def start(self, port: int = 0) -> int:
        self._server = await asyncio.start_server(self._handle, LISTEN_HOST, port, limit=_HEAD_LIMIT)
        return self.port

    async def close(self) -> None:
        if self._server is None:
            return
        self._server.close()
        for task in list(self._connections):
            task.cancel()
        await asyncio.gather(*self._connections, return_exceptions=True)
        await self._server.wait_closed()
        self._server = None

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is None:  # start_server always runs a handler in a task
            writer.close()
            return
        self._connections.add(task)
        try:
            await self._serve((reader, writer))
        except (ConnectionError, OSError, EOFError, asyncio.TimeoutError, asyncio.LimitOverrunError, ValueError):
            logger.debug("browser proxy connection ended early", exc_info=True)
        finally:
            self._connections.discard(task)
            writer.close()

    async def _serve(self, client: Streams) -> None:
        raw = await asyncio.wait_for(client[0].readuntil(b"\r\n\r\n"), _HEAD_TIMEOUT_S)
        try:
            request = _parse_request(raw)
        except ValueError:
            await _reply(client[1], 400)
            return
        upstream = await self._open(request, client[1])
        if upstream is None:
            return
        try:
            await self._relay(client, upstream, request)
        finally:
            upstream[1].close()

    async def _open(self, request: _Request, client: asyncio.StreamWriter) -> Streams | None:
        """A connection to an address the policy allows for *request*, or ``None`` after telling the browser."""
        clock = asyncio.get_running_loop().time
        deadline = clock() + request.answer_within
        try:
            addresses = await resolve_egress_addresses(
                request.host,
                internal=self.internal,
                timeout=min(_RESOLVE_TIMEOUT_S, request.answer_within),
                resolve=self._resolve,
            )
        except Exception as exc:  # a policy that cannot answer refuses
            logger.warning("Browser connection refused: %s:%d (%s)", request.host, request.port, type(exc).__name__)
            await _reply(client, 403)
            return None
        for address in addresses:
            left = deadline - clock()
            if left <= 0:
                break
            try:
                return await asyncio.wait_for(self._dial(address, request.port), min(_CONNECT_TIMEOUT_S, left))
            except (OSError, asyncio.TimeoutError):
                continue
        await _reply(client, 502)
        return None

    async def _relay(self, client: Streams, upstream: Streams, request: _Request) -> None:
        if request.method == "CONNECT":
            client[1].write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await client[1].drain()
        else:
            upstream[1].write(request.head)
            await upstream[1].drain()
        if request.method == "CONNECT" or request.upgrade:
            await _first_done(_pipe(client[0], upstream[1]), _pipe(upstream[0], client[1]))
        else:
            await _first_done(_send_request_body(client, upstream, request), _send_response(upstream, client))


async def serve(public_port: int, internal_port: int, *, exit_with_stdin: bool) -> None:
    """Run both listeners; report their ports on stdout; stop when the supervising process goes away."""
    public, internal = EgressProxy(), EgressProxy(internal=True)
    ports = {"public": await public.start(public_port), "internal": await internal.start(internal_port)}
    sys.stdout.write(f"{PORTS_MARKER}{json.dumps(ports)}\n")
    sys.stdout.flush()
    try:
        if exit_with_stdin:
            await asyncio.to_thread(sys.stdin.buffer.read)
        else:
            await asyncio.Event().wait()
    finally:
        with contextlib.suppress(asyncio.CancelledError):
            await public.close()
            await internal.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Loopback egress proxy for AutoBot browsers")
    parser.add_argument("--public-port", type=int, default=0)
    parser.add_argument("--internal-port", type=int, default=0)
    parser.add_argument("--exit-with-stdin", action="store_true")
    args = parser.parse_args()
    setup_logging()  # an unwritable log directory costs the file only; the console keeps every record
    asyncio.run(serve(args.public_port, args.internal_port, exit_with_stdin=args.exit_with_stdin))


if __name__ == "__main__":
    main()
