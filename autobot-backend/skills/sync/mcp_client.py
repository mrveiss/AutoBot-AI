# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Transport-agnostic MCP client (Issue #2133).

Supports the full MCP spec: tool discovery, tool invocation, resource
listing, resource subscriptions, and prompt templates — over any transport
(stdio, SSE, or HTTP).

Usage::

    from skills.sync.mcp_client import MCPClient
from autobot_shared.logging_manager import get_logger

    async with MCPClient("stdio://npx -y @modelcontextprotocol/server-fs /tmp") as client:
        tools = await client.discover_tools()
        result = await client.call_tool("read_file", {"path": "/tmp/hello.txt"})
"""

import asyncio
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Dict, List

from autobot_shared.logging_manager import get_logger
from autobot_shared.security.redaction import redact_provider_error
from autobot_shared.ssot_config import config
from security.content_firewall import (
    ContentSource,
    ContentWithheld,
    TextMode,
    apply_verdict,
    get_content_firewall,
    result_text,
)
from security.withheld_notices import UNCHECKED, WITHHELD_STATUS, note_withheld
from services.mcp_isolation_config import BridgePolicy
from skills.sync.mcp_transport import MCPTransport, create_transport
from type_defs.mcp import (
    MCPPromptDefinition,
    MCPResourceDefinition,
    MCPToolDefinition,
)

logger = get_logger(__name__)

# Incrementing per-client request counter start
_INIT_REQ_ID = 1


@dataclass(frozen=True)
class RejectedTool:
    """A tool the server advertised that we could not accept (#17467).

    ``name`` is best-effort: a payload malformed enough to have no usable name
    yields ``None`` rather than crashing the discovery that is reporting it.
    """

    name: str | None
    reason: str


@dataclass(frozen=True)
class ToolDiscovery:
    """What one server's `tools/list` yielded: what we took, and what we refused."""

    accepted: List[MCPToolDefinition] = field(default_factory=list)
    rejected: List[RejectedTool] = field(default_factory=list)


def _rejection_reason(exc: Exception) -> str:
    """Why a tool was refused, WITHOUT echoing what it contained (#17467).

    The first version passed the validator's message through
    ``redact_provider_error``, which was not enough and failed for an
    instructive reason. ``redact_text`` masks ``Authorization: Bearer <token>``
    correctly on its own -- but pydantic embeds the offending input in its
    message AND truncates it, yielding fragments like
    ``'inputS...Bearer sk-secret-value'``. The validator's own truncation breaks
    the very prefix the redactor matches on, so the token survived.

    **A redactor is not a substitute for not including the data.** A pattern
    matcher can only mask shapes it can still recognise, and anything that
    reformats the text first can destroy the shape while keeping the secret.

    So the reason is built from the validator's STRUCTURE -- which field, which
    failure kind -- and never from its rendered message or its ``input`` value.
    `description: missing; inputSchema: model_type` tells an operator what to fix
    and cannot carry a credential. Non-pydantic exceptions fall back to the
    provider redactor, where there is no structure to use.
    """
    errors = getattr(exc, "errors", None)
    if callable(errors):
        try:
            parts = {
                f"{'.'.join(str(p) for p in err.get('loc', ())) or '<root>'}: {err.get('type', 'invalid')}"
                for err in errors()
            }
        except Exception:  # noqa: BLE001 - a validator that cannot describe itself falls back below
            parts = set()
        if parts:
            return "; ".join(sorted(parts)[:6])
    return redact_provider_error(exc)


def _advertised_name(raw: Any) -> str | None:
    """The tool's advertised name, or None -- never raising (#17467).

    The previous code read ``raw.get("name")`` *inside* the ``except`` handler,
    so a non-dict entry raised ``AttributeError`` from the error path itself and
    aborted discovery for every remaining tool. An error reporter that can fail
    on the input it is reporting is worse than the error it describes.
    """
    if isinstance(raw, dict):
        value = raw.get("name")
        return value if isinstance(value, str) else None
    return None


class MCPClient:
    """Transport-agnostic MCP client.

    Pass a server URI and the correct transport is selected automatically.
    All public methods are safe to call concurrently — a per-client lock
    serialises send/receive pairs on transports that are not natively
    multiplexed (stdio and HTTP).
    """

    def __init__(
        self,
        server_uri: str,
        timeout: float = config.timeout.mcp_call,
        guard_egress: bool | None = None,
        extra_headers: dict[str, str] | None = None,
        resource_policy: BridgePolicy | None = None,
    ) -> None:
        """Create a client for the given server URI.

        Args:
            server_uri: ``stdio://``, ``sse://``, ``http://`` or ``https://``
            timeout:    seconds to wait for each response
            guard_egress: SSRF policy (#13625) for the remote transports —
                ``None`` (default) skips guarding, unchanged for every
                existing caller. Pass explicitly for a user-configured
                remote server (#11542).
            extra_headers: Headers merged into every remote-transport request
                — e.g. an ``Authorization`` header built from a stored
                credential (#11542). Ignored by the stdio transport.
            resource_policy: cpu/memory/nofile rlimits (#3229) the spawned
                subprocess self-applies before exec — stdio transport only
                (#11542). Ignored by the remote transports.
        """
        self._transport: MCPTransport = create_transport(
            server_uri,
            timeout=timeout,
            guard_egress=guard_egress,
            extra_headers=extra_headers,
            resource_policy=resource_policy,
        )
        self._timeout = timeout
        self._req_id = _INIT_REQ_ID
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # Context-manager interface
    # ------------------------------------------------------------------

    async def __aenter__(self) -> "MCPClient":
        await self._transport.connect()
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self._transport.close()

    # ------------------------------------------------------------------
    # Low-level RPC
    # ------------------------------------------------------------------

    async def _call(self, method: str, params: Dict[str, Any] | None = None) -> Any:
        """Send a JSON-RPC request and return the ``result`` value.

        Raises :class:`MCPError` if the server returns an ``error`` field.
        """
        async with self._lock:
            req_id = self._req_id
            self._req_id += 1
            payload: Dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
            if params is not None:
                payload["params"] = params
            await self._transport.send(payload)
            response = await self._transport.receive()

        if "error" in response:
            err = response["error"]
            raise MCPError(
                code=err.get("code", -1),
                message=err.get("message", "unknown error"),
                data=err.get("data"),
            )
        return response.get("result")

    # ------------------------------------------------------------------
    # Tool operations
    # ------------------------------------------------------------------

    async def discover_tools_detailed(self) -> "ToolDiscovery":
        """Tools advertised by the server, with the ones we rejected and why (#17467).

        A tool that fails validation used to vanish: it was absent from the
        returned list and the reason existed only in a backend log line. An
        operator saw four of six tools and had nothing to ask. *Nothing found*
        and *we rejected what we found* were the same answer.

        Rejections are returned, not raised -- one malformed tool must not cost
        the server its other tools. The distinction the caller needs is which
        happened, and that is now in the value rather than in a log.

        Reasons pass through ``redact_provider_error`` before they leave here.
        An MCP server is an external provider and its validation messages quote
        the payload, so they can carry hosts, paths or credentials
        (REDACTION_BOUNDARY.md names this the provider-exception shape).
        """
        result = await self._call("tools/list", {})
        raw_tools: List[Any] = (result or {}).get("tools", [])
        accepted: List[MCPToolDefinition] = []
        rejected: List[RejectedTool] = []
        for raw in raw_tools:
            try:
                accepted.append(MCPToolDefinition.model_validate(raw))
            except Exception as exc:  # noqa: BLE001
                rejected.append(RejectedTool(name=_advertised_name(raw), reason=_rejection_reason(exc)))
        logger.info(
            "MCPClient: discovered %d tools, rejected %d",
            len(accepted),
            len(rejected),
        )
        for bad in rejected:
            logger.warning("MCPClient: rejected tool %s: %s", bad.name or "<unnamed>", bad.reason)
        return ToolDiscovery(accepted=accepted, rejected=rejected)

    async def discover_tools(self) -> List[MCPToolDefinition]:
        """The accepted tools only — see :meth:`discover_tools_detailed` for rejections.

        Kept so existing callers are unchanged, and implemented over the same
        pass rather than duplicating the loop: one truth, two views.
        """
        return (await self.discover_tools_detailed()).accepted

    async def call_tool(self, name: str, arguments: Dict[str, Any] | None = None) -> Any:
        """Invoke a named tool on the MCP server.

        Args:
            name:      Tool name as returned by :meth:`discover_tools`.
            arguments: Key/value arguments matching the tool's ``inputSchema``.

        Returns:
            The firewall-inspected ``result`` value from the server's JSON-RPC response.
        """
        params: Dict[str, Any] = {"name": name, "arguments": arguments or {}}
        result = await self._call("tools/call", params)
        logger.debug("MCPClient: tool %s returned %s", name, type(result).__name__)
        # #10552: inspect MCP tool output through the content firewall
        if result is not None:
            result = await _screened(result, label=name, what="tool output")
        return result

    # ------------------------------------------------------------------
    # Resource operations
    # ------------------------------------------------------------------

    async def list_resources(self) -> List[MCPResourceDefinition]:
        """List all resources exposed by the MCP server.

        Returns:
            List of :class:`~type_defs.mcp.MCPResourceDefinition` objects.
        """
        result = await self._call("resources/list", {})
        raw_resources: List[Dict[str, Any]] = (result or {}).get("resources", [])
        resources = []
        for raw in raw_resources:
            try:
                resources.append(MCPResourceDefinition.model_validate(raw))
            except Exception as exc:  # noqa: BLE001
                logger.warning("MCPClient: could not parse resource %s: %s", raw.get("uri"), exc)
        logger.info("MCPClient: found %d resources", len(resources))
        return resources

    async def subscribe_resource(self, uri: str) -> "ResourceSubscription":
        """Subscribe to change notifications for a resource URI.

        Sends ``resources/subscribe`` and returns an async context manager
        that yields notification payloads as they arrive.

        Args:
            uri: Resource URI as returned by :meth:`list_resources`.

        Returns:
            A :class:`ResourceSubscription` context manager.
        """
        await self._call("resources/subscribe", {"uri": uri})
        logger.info("MCPClient: subscribed to resource %s", uri)
        return ResourceSubscription(uri=uri, transport=self._transport, timeout=self._timeout)

    async def read_resource(self, uri: str) -> Any:
        """Read the current content of a resource.

        Args:
            uri: Resource URI.

        Returns:
            The firewall-inspected resource content from the server response.
        """
        result = await self._call("resources/read", {"uri": uri})
        logger.debug("MCPClient: read resource %s", uri)
        # #10552: inspect MCP resource content through the content firewall
        if result is not None:
            result = await _screened(result, label=f"resource:{uri}", what="resource")
        return result

    # ------------------------------------------------------------------
    # Prompt operations
    # ------------------------------------------------------------------

    async def list_prompts(self) -> List[MCPPromptDefinition]:
        """List all prompt templates available on the MCP server.

        Returns:
            List of :class:`~type_defs.mcp.MCPPromptDefinition` objects.
        """
        result = await self._call("prompts/list", {})
        raw_prompts: List[Dict[str, Any]] = (result or {}).get("prompts", [])
        prompts = []
        for raw in raw_prompts:
            try:
                prompts.append(MCPPromptDefinition.model_validate(raw))
            except Exception as exc:  # noqa: BLE001
                logger.warning("MCPClient: could not parse prompt %s: %s", raw.get("name"), exc)
        logger.info("MCPClient: found %d prompts", len(prompts))
        return prompts

    async def get_prompt(self, name: str, arguments: Dict[str, str] | None = None) -> Any:
        """Retrieve a rendered prompt template.

        Args:
            name:      Prompt name as returned by :meth:`list_prompts`.
            arguments: Template argument values.

        Returns:
            The raw prompt result from the server.
        """
        params: Dict[str, Any] = {"name": name}
        if arguments:
            params["arguments"] = arguments
        return await self._call("prompts/get", params)


# ---------------------------------------------------------------------------
# Resource subscription helper
# ---------------------------------------------------------------------------


class ResourceSubscription:
    """Async context manager that yields resource-change notifications.

    Receives raw JSON-RPC notifications pushed by the server after a
    ``resources/subscribe`` call.  The caller iterates with ``async for``::

        async with await client.subscribe_resource("file:///tmp/data.json") as sub:
            async for notification in sub:
                process(notification)
    """

    def __init__(self, uri: str, transport: MCPTransport, timeout: float) -> None:
        self._uri = uri
        self._transport = transport
        self._timeout = timeout

    async def __aenter__(self) -> "ResourceSubscription":
        return self

    async def __aexit__(self, *_: Any) -> None:
        pass

    def __aiter__(self) -> AsyncIterator[Dict[str, Any]]:
        return self._notification_stream()

    async def _notification_stream(self) -> AsyncIterator[Dict[str, Any]]:
        """Yield server-push notifications for the subscribed resource."""
        while True:
            try:
                msg = await asyncio.wait_for(self._transport.receive(), timeout=self._timeout)
            except (asyncio.TimeoutError, TimeoutError):
                logger.debug(
                    "ResourceSubscription: timeout waiting for %s notification",
                    self._uri,
                )
                return
            except EOFError:
                logger.info("ResourceSubscription: transport closed for %s", self._uri)
                return
            # MCP resource notifications arrive as method="notifications/resources/updated"
            if msg.get("method") in (
                "notifications/resources/updated",
                "resources/updated",
            ):
                yield msg
            else:
                logger.debug(
                    "ResourceSubscription: ignored unrelated message method=%s",
                    msg.get("method"),
                )


# ---------------------------------------------------------------------------
# Error type
# ---------------------------------------------------------------------------


async def _screened(result: Any, *, label: str, what: str) -> Any:
    """*result* as the content firewall lets it travel on (#10552, #23706); raises when it is withheld."""
    try:
        verdict = await get_content_firewall().inspect(
            result_text(result),
            source=ContentSource.MCP,
            context_label=label,
            mode=TextMode.READ,
            structured=not isinstance(result, str),
        )
        if not (verdict.blocked or verdict.escalated):
            safe = apply_verdict(verdict, result)
            if not verdict.unclean:  # withheld is raised: a replaced mapping would count as a successful call
                return safe
        detail = ""
    except Exception as exc:  # noqa: BLE001 -- any failure must withhold, and its message may quote the result
        logger.warning("MCPClient: inspection of %s failed: %s", label, type(exc).__name__)
        note_withheld(ContentSource.MCP.value, UNCHECKED)
        detail = " (inspection failed)"
    raise MCPContentWithheld(code=-32603, message=f"MCP {what}: {WITHHELD_STATUS}{detail}")


class MCPError(Exception):
    """Raised when the MCP server returns a JSON-RPC error object."""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(f"MCP error {code}: {message}")
        self.code = code
        self.data = data


class MCPContentWithheld(MCPError, ContentWithheld):
    """The server answered, and the content firewall withheld the answer (#23706)."""
