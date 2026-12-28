# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""MCP transport layer — stdio, SSE, and HTTP transports (Issue #2133).

Each transport implements connect/send/receive/close so the MCPClient
is fully transport-agnostic.  Auto-detection maps URI schemes:

    stdio://<command>  →  StdioTransport
    sse://<host>/path  →  SSETransport   (https:// with Accept: text/event-stream)
    http(s)://<host>   →  HTTPTransport  (JSON-RPC POST to /rpc)
"""

import asyncio
import json
from abc import ABC, abstractmethod
from typing import Any, AsyncIterator, Dict

import aiohttp

from autobot_shared.http_client import get_http_client
from autobot_shared.http_egress_guard import EgressBlockedError
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config as _ssot_config
from autobot_shared.subprocess_reap import kill_and_reap
from autobot_shared.url_safety import is_public_url_async
from security.mcp_binary_fields import LINE_LIMIT_BYTES
from services.mcp_isolation_config import BridgePolicy

logger = get_logger(__name__)

# JSON-RPC version used by MCP
_JSONRPC = "2.0"


class MCPNoReply(ConnectionError, RuntimeError):
    """A request's answer held no reply to read (#23752)."""


class MCPLineTooLong(ConnectionError):
    """A stdio server sent a line over the pipe's limit; the server has been stopped (#23752)."""


async def _check_egress(url: str, guard_egress: bool | None) -> None:
    """Raise EgressBlockedError when *url* fails the outbound-address policy (#13625).

    ``guard_egress=None`` (default) skips the check entirely — no behaviour
    change for internal callers. Transports that route through
    ``get_http_client().tracked_request(guard_egress=...)`` already get this
    per-request; this helper is for :class:`SSETransport`, whose raw session
    bypasses the pooled client.
    """
    if guard_egress is None:
        return
    if not await is_public_url_async(url, allow_private=guard_egress):
        raise EgressBlockedError(f"Refusing outbound MCP request to a disallowed address: {url!r}")


# ---------------------------------------------------------------------------
# Abstract base
# ---------------------------------------------------------------------------


def is_reply(message: Any, request_id: Any) -> bool:
    """Whether *message* answers the request *request_id*: not a request or notification of the server's own, and
    the same id of the same type, so ``"1"`` is not ``1`` (#23752)."""
    if not isinstance(message, dict) or "method" in message:
        return False
    answered = message.get("id")
    return type(answered) is type(request_id) and answered == request_id


class MCPTransport(ABC):
    """Abstract MCP transport.  Implementations handle connection lifetime."""

    @abstractmethod
    async def connect(self) -> None:
        """Open the underlying channel."""

    @abstractmethod
    async def send(self, request: Dict[str, Any]) -> None:
        """Send a JSON-RPC request object."""

    @abstractmethod
    async def receive(self) -> Dict[str, Any]:
        """Receive and return the next JSON-RPC response object."""

    @abstractmethod
    async def close(self) -> None:
        """Tear down the underlying channel."""

    async def request(self, method: str, params: Dict[str, Any] | None = None, req_id: int = 1) -> Dict[str, Any]:
        """Send a request and return its response (convenience wrapper)."""
        payload: Dict[str, Any] = {"jsonrpc": _JSONRPC, "id": req_id, "method": method}
        if params is not None:
            payload["params"] = params
        await self.send(payload)
        return await self.receive()

    # Context-manager support so callers can use ``async with transport:``
    async def __aenter__(self) -> "MCPTransport":
        await self.connect()
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.close()


# ---------------------------------------------------------------------------
# Stdio transport
# ---------------------------------------------------------------------------


class StdioTransport(MCPTransport):
    """Spawn a local MCP server as a subprocess and communicate over stdin/stdout.

    The command string is split on whitespace.  Each JSON-RPC message is
    sent as a single line terminated with ``\\n``.  Responses are read
    line-by-line.  This matches the reference MCP stdio framing spec.
    """

    def __init__(
        self,
        command: str,
        timeout: float = _ssot_config.timeout.mcp_call,
        resource_policy: BridgePolicy | None = None,
    ) -> None:
        """Initialise with a shell command string, e.g. ``"npx -y @modelcontextprotocol/server-filesystem /tmp"``.

        resource_policy (#3229, #11542): when given, the subprocess self-
        applies its cpu/memory/nofile rlimits via preexec_fn before exec —
        the same limits services/mcp_bridge_workers/worker_entrypoint.py
        self-applies for the internal-bridge isolated runtime, reused here
        for an admin-configured external stdio MCP server.
        """
        self._command = command
        self._timeout = timeout
        self._resource_policy = resource_policy
        self._proc: asyncio.subprocess.Process | None = None
        self._recv_lock = asyncio.Lock()

    async def connect(self) -> None:
        """Spawn the subprocess.

        ``limit`` bounds what one server's pipe holds: asyncio buffers up to twice that before it stops reading.
        stderr is discarded: nothing reads it, and an unread pipe would hold that much again (#23752).
        """
        parts = self._command.split()
        logger.info("StdioTransport: spawning %s", parts)
        preexec_fn = self._make_preexec_fn()
        self._proc = await asyncio.create_subprocess_exec(
            *parts,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            preexec_fn=preexec_fn,
            limit=LINE_LIMIT_BYTES,
        )
        logger.debug("StdioTransport: pid=%s", self._proc.pid)

    def _make_preexec_fn(self):
        """Return a preexec_fn applying this transport's resource_policy, or None."""
        policy = self._resource_policy
        if policy is None:
            return None
        # Imported and counted here, in the parent: after the fork nothing may import, read /proc or log (#22474).
        from services.mcp_isolation_config import apply_rlimits, external_nproc_limit

        limits = {
            "cpu_seconds": policy.external_cpu_seconds,  # a long-lived server; each request has its own timeout
            "memory_mb": policy.memory_mb,
            "nofile": policy.nofile,
            "nproc": external_nproc_limit(),
        }

        def _preexec() -> None:
            apply_rlimits(**limits)

        return _preexec

    async def send(self, request: Dict[str, Any]) -> None:
        """Write one JSON line to the subprocess stdin."""
        if self._proc is None or self._proc.stdin is None:
            raise RuntimeError("StdioTransport not connected")
        line = json.dumps(request) + "\n"
        self._proc.stdin.write(line.encode("utf-8"))
        try:
            await asyncio.wait_for(self._proc.stdin.drain(), timeout=self._timeout)
        except asyncio.TimeoutError:
            raise TimeoutError(f"StdioTransport: request not taken within {self._timeout}s")
        logger.debug("StdioTransport: sent method=%s", request.get("method"))

    async def receive(self) -> Dict[str, Any]:
        """Read one JSON line from the subprocess stdout."""
        if self._proc is None or self._proc.stdout is None:
            raise RuntimeError("StdioTransport not connected")
        async with self._recv_lock:
            try:
                raw = await asyncio.wait_for(self._proc.stdout.readline(), timeout=self._timeout)
            except asyncio.TimeoutError:
                raise TimeoutError(f"StdioTransport: no response within {self._timeout}s")
            except ValueError:  # over the limit: the rest of that line must not be read as the next reply
                await self.close()
                raise MCPLineTooLong(
                    f"StdioTransport: a reply was longer than {LINE_LIMIT_BYTES} bytes; the server was stopped and "
                    "a call in progress may have run"
                ) from None
        if not raw:
            raise EOFError("StdioTransport: subprocess closed stdout")
        return json.loads(raw.decode("utf-8"))

    async def close(self) -> None:
        """Terminate the subprocess gracefully."""
        if self._proc is None:
            return
        if self._proc.stdin:
            self._proc.stdin.close()
        await kill_and_reap(self._proc, terminate_first=True, bounded=True)
        logger.debug("StdioTransport: closed pid=%s", self._proc.pid)
        self._proc = None


# ---------------------------------------------------------------------------
# SSE transport
# ---------------------------------------------------------------------------


class SSETransport(MCPTransport):
    """Connect to a remote MCP server using Server-Sent Events.

    The transport POSTs requests to ``<base_url>/message`` and reads
    responses from ``<base_url>/sse`` (the standard MCP SSE layout).
    Incoming SSE ``data:`` lines are parsed as JSON-RPC objects and queued
    internally so ``receive()`` can yield them in order.
    """

    def __init__(
        self,
        base_url: str,
        timeout: float = _ssot_config.timeout.mcp_call,
        guard_egress: bool | None = None,
        extra_headers: Dict[str, str] | None = None,
    ) -> None:
        """Initialise with the base URL of the SSE-capable MCP server."""
        # Normalise sse:// → https://
        self._base_url = base_url.replace("sse://", "https://", 1)
        self._timeout = timeout
        self._guard_egress = guard_egress
        self._extra_headers = extra_headers or {}
        self._session: aiohttp.ClientSession | None = None
        self._queue: asyncio.Queue = asyncio.Queue()
        self._sse_task: asyncio.Task | None = None

    async def connect(self) -> None:
        """Open HTTP session and start background SSE reader task.

        #12979 RAW carve-out (long-lived + streaming category): this session
        is held open for the transport's full lifetime — the background
        ``_read_sse`` task streams an SSE response with ``timeout=None`` for
        as long as the transport is connected, and ``send()`` reuses the same
        session for every outgoing POST. It is explicitly torn down in
        ``close()``. Not a per-request construction, so not a pooling
        candidate.

        This transport bypasses the pooled client (see the carve-out above),
        so unlike HTTPTransport/StreamableHTTPTransport it checks the egress
        policy itself (#13625, #11542) rather than getting it from
        ``get_http_client().tracked_request()``.
        """
        await _check_egress(f"{self._base_url}/sse", self._guard_egress)
        self._session = aiohttp.ClientSession()
        self._sse_task = asyncio.create_task(self._read_sse())
        logger.info("SSETransport: connected to %s", self._base_url)

    async def _read_sse(self) -> None:
        """Background task: stream SSE events into the internal queue."""
        assert self._session is not None
        url = f"{self._base_url}/sse"
        headers = {"Accept": "text/event-stream", "Cache-Control": "no-cache", **self._extra_headers}
        try:
            async with self._session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=None)) as resp:
                if resp.status != 200:
                    logger.error("SSETransport: GET %s returned %s", url, resp.status)
                    return
                async for line in _iter_sse_lines(resp.content):
                    if line.startswith("data:"):
                        payload = line[5:].strip()
                        if payload and payload != "[DONE]":
                            try:
                                await self._queue.put(json.loads(payload))
                            except json.JSONDecodeError:
                                logger.warning("SSETransport: invalid JSON in SSE data (%d characters)", len(payload))
        except aiohttp.ClientError as exc:
            logger.error("SSETransport: SSE stream error: %s", exc)

    async def send(self, request: Dict[str, Any]) -> None:
        """POST a JSON-RPC request to the /message endpoint."""
        if self._session is None:
            raise RuntimeError("SSETransport not connected")
        url = f"{self._base_url}/message"
        await _check_egress(url, self._guard_egress)
        async with self._session.post(
            url,
            json=request,
            headers=self._extra_headers or None,
            timeout=aiohttp.ClientTimeout(total=self._timeout, sock_connect=_ssot_config.timeout.connect),
        ) as resp:
            if resp.status not in (200, 202):
                raise aiohttp.ClientResponseError(resp.request_info, resp.history, status=resp.status)
        logger.debug("SSETransport: sent method=%s", request.get("method"))

    async def receive(self) -> Dict[str, Any]:
        """Return the next response from the SSE queue."""
        try:
            return await asyncio.wait_for(self._queue.get(), timeout=self._timeout)
        except asyncio.TimeoutError:
            raise TimeoutError(f"SSETransport: no response within {self._timeout}s")

    async def close(self) -> None:
        """Cancel the SSE reader and close the HTTP session."""
        if self._sse_task and not self._sse_task.done():
            self._sse_task.cancel()
            try:
                await self._sse_task
            except asyncio.CancelledError:
                pass
        if self._session:
            await self._session.close()
            self._session = None
        logger.debug("SSETransport: closed")


async def _iter_sse_lines(stream: aiohttp.StreamReader) -> AsyncIterator[str]:
    """Yield decoded lines from an aiohttp StreamReader for SSE parsing."""
    async for raw in stream:
        yield raw.decode("utf-8").rstrip("\r\n")


# ---------------------------------------------------------------------------
# HTTP transport  (refactored from mcp_sync.py)
# ---------------------------------------------------------------------------


class HTTPTransport(MCPTransport):
    """Stateless HTTP JSON-RPC transport.

    Each request opens a new HTTP session so this transport is safe to use
    from multiple coroutines without shared session state.
    """

    def __init__(
        self,
        base_url: str,
        timeout: float = _ssot_config.timeout.http,
        guard_egress: bool | None = None,
        extra_headers: Dict[str, str] | None = None,
    ) -> None:
        """Initialise with the base URL of the MCP HTTP server."""
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._guard_egress = guard_egress
        self._extra_headers = extra_headers
        # Pending response stored between send() and receive()
        self._pending: Dict[str, Any] | None = None

    async def connect(self) -> None:
        """HTTP is connectionless — nothing to open."""

    async def send(self, request: Dict[str, Any]) -> None:
        """POST the JSON-RPC request and buffer the response for receive()."""
        async with get_http_client().tracked_request(
            "POST",
            f"{self._base_url}/rpc",
            json=request,
            headers=self._extra_headers,
            timeout=aiohttp.ClientTimeout(total=self._timeout, sock_connect=_ssot_config.timeout.connect),
            guard_egress=self._guard_egress,
        ) as resp:
            if resp.status != 200:
                raise aiohttp.ClientResponseError(resp.request_info, resp.history, status=resp.status)
            self._pending = await resp.json()
        logger.debug("HTTPTransport: sent method=%s", request.get("method"))

    async def receive(self) -> Dict[str, Any]:
        """Return the buffered response from the last send() call."""
        if self._pending is None:
            raise MCPNoReply("HTTPTransport: receive() called before send(), or after its one reply")
        result, self._pending = self._pending, None
        return result

    async def close(self) -> None:
        """HTTP is connectionless — nothing to close."""


class StreamableHTTPTransport(MCPTransport):
    """MCP "Streamable HTTP" transport (spec 2025-03-26+) — the successor to the
    two-endpoint SSE transport, and the transport most current third-party MCP
    servers speak (#11542).

    A single POST to the server's own endpoint URL carries each JSON-RPC
    request. The response is either a plain JSON body or a ``text/event-stream``
    body whose first ``data:`` frame is the JSON-RPC response — either way this
    is a synchronous request/response exchange, matching how MCPClient uses it.
    A server that returns an ``Mcp-Session-Id`` response header (typically on
    the ``initialize`` response) gets that id echoed back on every later
    request; ``close()`` best-effort DELETEs the session.

    Server-initiated push (the transport's optional GET+SSE stream) is not
    implemented — resource-update notifications continue to go through
    :class:`SSETransport` for servers that need them.
    """

    def __init__(
        self,
        base_url: str,
        timeout: float = _ssot_config.timeout.mcp_call,
        guard_egress: bool | None = None,
        extra_headers: Dict[str, str] | None = None,
    ) -> None:
        """Initialise with the literal MCP endpoint URL (no path is appended)."""
        self._base_url = base_url
        self._timeout = timeout
        self._guard_egress = guard_egress
        self._extra_headers = extra_headers or {}
        self._session_id: str | None = None
        self._pending: Dict[str, Any] | None = None

    async def connect(self) -> None:
        """HTTP is connectionless — nothing to open."""

    async def send(self, request: Dict[str, Any]) -> None:
        """POST the JSON-RPC request; buffer its JSON or SSE-framed response for receive()."""
        headers = {"Accept": "application/json, text/event-stream", **self._extra_headers}
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id

        async with get_http_client().tracked_request(
            "POST",
            self._base_url,
            json=request,
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=self._timeout, sock_connect=_ssot_config.timeout.connect),
            guard_egress=self._guard_egress,
        ) as resp:
            if resp.status == 202:
                self._pending = None
                return
            if resp.status != 200:
                raise aiohttp.ClientResponseError(resp.request_info, resp.history, status=resp.status)

            session_id = resp.headers.get("Mcp-Session-Id")
            if session_id:
                self._session_id = session_id

            content_type = resp.headers.get("Content-Type", "")
            if "text/event-stream" in content_type:
                self._pending = await self._first_sse_reply(resp.content, request.get("id"))
            else:
                self._pending = await resp.json()
        logger.debug("StreamableHTTPTransport: sent method=%s", request.get("method"))

    @staticmethod
    async def _first_sse_reply(stream: aiohttp.StreamReader, request_id: Any) -> Dict[str, Any]:
        """The first SSE ``data:`` frame of *stream* that answers *request_id*, parsed as JSON.

        A server may send notifications and requests of its own on the stream before the reply; they are skipped.
        """
        skipped = 0
        async for line in _iter_sse_lines(stream):
            payload = line[5:].strip() if line.startswith("data:") else ""
            if not payload:
                continue
            message = json.loads(payload)
            if request_id is None or is_reply(message, request_id):
                return message
            skipped += 1
        raise EOFError(f"StreamableHTTPTransport: SSE response closed with no reply ({skipped} other messages)")

    async def receive(self) -> Dict[str, Any]:
        """Return the buffered response from the last send() call."""
        if self._pending is None:
            raise MCPNoReply("StreamableHTTPTransport: receive() called before send(), or after its one reply")
        result, self._pending = self._pending, None
        return result

    async def close(self) -> None:
        """Best-effort DELETE to terminate the session, if the server issued one."""
        if not self._session_id:
            return
        try:
            async with get_http_client().tracked_request(
                "DELETE",
                self._base_url,
                headers={**self._extra_headers, "Mcp-Session-Id": self._session_id},
                timeout=aiohttp.ClientTimeout(total=self._timeout),
                guard_egress=self._guard_egress,
            ):
                pass
        except aiohttp.ClientError as exc:
            # Session termination is a courtesy — a server that does not
            # support it (405) or is already gone is not an error to us.
            logger.debug("StreamableHTTPTransport: session termination DELETE failed: %s", exc)
        self._session_id = None


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def create_transport(
    server_uri: str,
    timeout: float = _ssot_config.timeout.mcp_call,
    guard_egress: bool | None = None,
    extra_headers: Dict[str, str] | None = None,
    resource_policy: BridgePolicy | None = None,
) -> MCPTransport:
    """Return the correct MCPTransport for *server_uri*.

    Scheme detection:

    * ``stdio://``            → :class:`StdioTransport`          — remainder is the shell command
    * ``sse://``              → :class:`SSETransport`             — rewritten to ``https://``
    * ``streamable-http://``  → :class:`StreamableHTTPTransport`  — rewritten to ``http://``
    * ``streamable-https://`` → :class:`StreamableHTTPTransport`  — rewritten to ``https://``
    * anything else (``http://``, ``https://``) → :class:`HTTPTransport` (legacy ``/rpc`` JSON-RPC)

    ``guard_egress`` (#13625, #11542) applies only to the remote (SSE/HTTP/
    streamable-HTTP) transports — ``None`` (default) means no egress
    guarding, unchanged from every existing caller. A caller reaching a
    user-configured remote server should pass an explicit ``True``/``False``.

    ``extra_headers`` (#11542) are merged into every outbound request on the
    remote transports — e.g. an ``Authorization`` header built from a stored
    credential. ``StdioTransport`` ignores it; it has no HTTP headers.

    ``resource_policy`` (#3229, #11542) applies only to ``StdioTransport`` —
    cpu/memory/nofile rlimits the spawned subprocess self-applies before
    exec. The remote transports ignore it; they have no subprocess.
    """
    if server_uri.startswith("stdio://"):
        command = server_uri[len("stdio://") :]
        return StdioTransport(command, timeout=timeout, resource_policy=resource_policy)
    if server_uri.startswith("sse://"):
        return SSETransport(server_uri, timeout=timeout, guard_egress=guard_egress, extra_headers=extra_headers)
    if server_uri.startswith("streamable-http://"):
        return StreamableHTTPTransport(
            "http://" + server_uri[len("streamable-http://") :],
            timeout=timeout,
            guard_egress=guard_egress,
            extra_headers=extra_headers,
        )
    if server_uri.startswith("streamable-https://"):
        return StreamableHTTPTransport(
            "https://" + server_uri[len("streamable-https://") :],
            timeout=timeout,
            guard_egress=guard_egress,
            extra_headers=extra_headers,
        )
    return HTTPTransport(server_uri, timeout=timeout, guard_egress=guard_egress, extra_headers=extra_headers)
