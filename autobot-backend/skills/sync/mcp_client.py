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
import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Dict, Iterator, List, NoReturn, TypeVar

from pydantic import BaseModel

from autobot_shared.logging_manager import get_logger
from autobot_shared.request_loss import lost_after_sending
from autobot_shared.security.redaction import redact_provider_error
from autobot_shared.ssot_config import config
from security import mcp_binary_fields as binary
from security.content_firewall import (
    ContentSource,
    ContentWithheld,
    TextMode,
    apply_verdict,
    get_content_firewall,
    result_text,
)
from security.mcp_binary_fields import SCREEN_MAX_CHARS
from security.structured_content import plain_text
from security.withheld_notices import UNCHECKED, WITHHELD_STATUS, note_withheld
from services.mcp_isolation_config import BridgePolicy
from skills.sync.mcp_transport import MCPTransport, create_transport, is_reply
from type_defs.mcp import CheckedListing, MCPPromptDefinition, MCPResourceDefinition, MCPToolDefinition

logger = get_logger(__name__)

_Listed = TypeVar("_Listed", bound=BaseModel)

# Incrementing per-client request counter start
_INIT_REQ_ID = 1

#: What a model is also told when the answer to a tool call is withheld.
RAN_NOTE = "The call ran; do not repeat it."
MAY_HAVE_RUN_NOTE = "The call may have run; do not repeat it without checking."
#: Digests of tool definitions that passed: a definition is checked once, and a changed one again.
_PASSED_DEFINITIONS: set[str] = set()
_PASSED_DEFINITIONS_KEPT = 2048
_LISTING_REFUSED = "the tool definition did not pass the content check"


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

    The reason is built from the validator's STRUCTURE -- which field, which failure kind -- and never from its
    rendered message or its ``input`` value: `description: missing; inputSchema: model_type` tells an operator what
    to fix and cannot carry a credential. A redactor over the message is not enough: pydantic quotes the offending
    input AND truncates it (``'inputS...Bearer sk-secret-value'``), which breaks the prefix the redactor matches on
    while the token survives. Other exceptions have no structure to use and fall back to the provider redactor.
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

    It is read while an entry is being refused: an error there would stop discovery for every remaining tool.
    """
    value = raw.get("name") if isinstance(raw, dict) else None
    return value if isinstance(value, str) else None


async def screened_value(
    value: Any, *, label: str, what: str, note: str = "", bridge: str = "", mode: TextMode = TextMode.READ
) -> Any:
    """*value* from an MCP server as the content firewall lets it travel on, a safe one unchanged (#23752).

    Raises :class:`MCPContentWithheld` when it is withheld. A string goes to the shared check as a one-item list,
    because that check frames a bare string and hands a safe structure back as it is. *note* ends the message of a
    withheld value. *bridge* names one of our bridges, whose tool *label* may return binary data (#23752).
    *mode* is for the dispatcher of our bridges, which takes it from the tool's registry entry; what another server
    sends is always checked as READ.
    """
    if isinstance(value, str):
        return (await _screened([value], label=label, what=what, note=note, mode=mode))[0]
    return await _screened(value, label=label, what=what, note=note, bridge=bridge, mode=mode)


async def raise_checked(exc: Exception, *, label: str) -> NoReturn:
    """Raise *exc* again; where its text may not travel on as it is, an error with what may (#23752)."""
    text = str(exc)
    if (safe := await screened_value(text, label=label, what="error")) != text:
        raise MCPError(code=-32603, message=safe) from None
    raise exc


def _over_limit(result: Any, data: int) -> str:
    """Why *result* is too long to be let through, or nothing: its strings, and apart from them its binary data."""
    if data > binary.BINARY_MAX_CHARS:
        return f"{data} characters of binary data, over the limit of {binary.BINARY_MAX_CHARS}"
    size = len(plain_text(result))
    if size <= SCREEN_MAX_CHARS:
        return ""
    part = binary.largest_part(result)
    where = f", most of it in {part}" if part else ""
    return f"{size} characters{where}, over the limit of {SCREEN_MAX_CHARS} for the check"


async def _checked(result: Any, text: str, *, label: str, mode: TextMode) -> tuple[Any, str]:
    """``(what the firewall lets travel on, "")``, or ``(None, why not)``."""
    verdict = await get_content_firewall().inspect(
        text,
        source=ContentSource.MCP,
        context_label=label,
        mode=mode,
        structured=not isinstance(result, str),
    )
    if not (verdict.blocked or verdict.escalated):
        safe = await asyncio.to_thread(lambda: apply_verdict(verdict, result))
        if not verdict.unclean:  # withheld is raised: a replaced mapping would count as a successful call
            return safe, ""
    return None, "flagged"


def _listed_strings(value: Any) -> Iterator[str]:
    """Every key and string of one listed entry."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from _listed_strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _listed_strings(item)


async def definition_passes(listed: Any, *, method: str = "tools/list") -> bool:
    """Whether one entry of a server's *method* listing may reach a model: every name and text in it (#23752).

    For a tool that is its name, description and parameter schema. An entry the check would clean does not pass,
    and neither does one the check could not read.
    """
    try:
        plain = listed.model_dump(by_alias=True) if isinstance(listed, BaseModel) else listed
        texts = list(_listed_strings(plain))
        digest = hashlib.sha256(json.dumps(texts).encode("utf-8")).hexdigest()
        if digest in _PASSED_DEFINITIONS:
            return True
        passed = await screened_value(texts, label=method, what="listing") == texts
    except MCPContentWithheld:
        return False
    except Exception as exc:  # noqa: BLE001 -- a definition too deep to read is refused, not the whole listing
        logger.warning("MCPClient: an entry of %s could not be read: %s", method, type(exc).__name__)
        return False
    if passed:
        if len(_PASSED_DEFINITIONS) >= _PASSED_DEFINITIONS_KEPT:
            _PASSED_DEFINITIONS.clear()
        _PASSED_DEFINITIONS.add(digest)
    return passed


async def _passing_entries(raw_entries: List[Any], model: type[_Listed], method: str) -> List[_Listed]:
    """The entries of a *method* listing that parse and pass the content check; the others are counted, unnamed."""
    accepted = CheckedListing()
    for raw in raw_entries:
        try:
            entry = model.model_validate(raw)
        except Exception as exc:  # noqa: BLE001
            logger.warning("MCPClient: could not parse an entry of %s: %s", method, type(exc).__name__)
            continue
        if await definition_passes(entry, method=method):
            accepted.append(entry)
        else:
            logger.warning("MCPClient: left out an entry of %s: it did not pass the content check", method)
    accepted.left_out = len(raw_entries) - len(accepted)
    return accepted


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

    async def _reply(self, req_id: int) -> Dict[str, Any]:
        """The server's answer to request *req_id*, within one time limit (#23752).

        Everything else it sends meanwhile is skipped: notifications, its own requests (nothing here answers them)
        and late replies to requests that were given up on. Because only the awaited id is taken, the connection
        stays usable after a timeout.
        """
        loop = asyncio.get_running_loop()
        deadline, skipped = loop.time() + self._timeout, 0
        try:
            while (remaining := deadline - loop.time()) > 0:
                try:
                    message = await asyncio.wait_for(self._transport.receive(), timeout=remaining)
                except (asyncio.TimeoutError, TimeoutError):
                    break
                if is_reply(message, req_id):
                    return message
                skipped += 1
                await asyncio.sleep(0)  # buffered messages must not hold the loop
            raise TimeoutError(f"MCPClient: no reply within {self._timeout}s")
        finally:
            if skipped:
                logger.warning("MCPClient: skipped %d messages that were not the awaited reply", skipped)

    async def _call(self, method: str, params: Dict[str, Any] | None = None) -> Any:
        """Send a JSON-RPC request and return the ``result`` value.

        Raises :class:`MCPError` if the server returns an ``error`` field, with that field as the content firewall
        lets it travel on; :class:`MCPContentWithheld` when it is withheld (#23752).
        """
        async with self._lock:
            req_id = self._req_id
            self._req_id += 1
            payload: Dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
            if params is not None:
                payload["params"] = params
            try:
                await self._transport.send(payload)
                response = await self._reply(req_id)
            except Exception as exc:
                if method == "tools/call" and lost_after_sending(exc):
                    lost = f"no reply to the tool call ({type(exc).__name__}). {MAY_HAVE_RUN_NOTE}"
                    raise MCPCallLost(lost) from None
                await raise_checked(exc, label=method)  # its text may quote what the server sent

        if "error" in response:
            note = MAY_HAVE_RUN_NOTE if method == "tools/call" else ""
            err = await screened_value(response["error"], label=method, what="error", note=note)
            raise MCPError(
                code=err.get("code", -1),
                message=err.get("message", err.get("content", "unknown error")),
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
                tool = MCPToolDefinition.model_validate(raw)
            except Exception as exc:  # noqa: BLE001
                rejected.append(RejectedTool(name=_advertised_name(raw), reason=_rejection_reason(exc)))
                continue
            if await definition_passes(tool):
                accepted.append(tool)
            else:  # no name: nothing of a refused definition is kept
                rejected.append(RejectedTool(name=None, reason=_LISTING_REFUSED))
        logger.info(
            "MCPClient: discovered %d tools, rejected %d",
            len(accepted),
            len(rejected),
        )
        for bad in rejected:
            logger.warning("MCPClient: rejected a tool: %s", bad.reason)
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
            result = await _screened(result, label=name, what="tool output", note=RAN_NOTE)
        return result

    # ------------------------------------------------------------------
    # Resource operations
    # ------------------------------------------------------------------

    async def list_resources(self) -> List[MCPResourceDefinition]:
        """List all resources exposed by the MCP server.

        Returns:
            List of :class:`~type_defs.mcp.MCPResourceDefinition` objects; one that does not pass is left out.
        """
        result = await self._call("resources/list", {})
        raw_resources: List[Dict[str, Any]] = (result or {}).get("resources", [])
        resources = await _passing_entries(raw_resources, MCPResourceDefinition, "resources/list")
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
            List of :class:`~type_defs.mcp.MCPPromptDefinition` objects; one that does not pass is left out.
        """
        result = await self._call("prompts/list", {})
        raw_prompts: List[Dict[str, Any]] = (result or {}).get("prompts", [])
        prompts = await _passing_entries(raw_prompts, MCPPromptDefinition, "prompts/list")
        logger.info("MCPClient: found %d prompts", len(prompts))
        return prompts

    async def get_prompt(self, name: str, arguments: Dict[str, str] | None = None) -> Any:
        """Retrieve a rendered prompt template.

        Args:
            name:      Prompt name as returned by :meth:`list_prompts`.
            arguments: Template argument values.

        Returns:
            The firewall-inspected prompt result from the server.
        """
        params: Dict[str, Any] = {"name": name}
        if arguments:
            params["arguments"] = arguments
        result = await self._call("prompts/get", params)
        if result is not None:
            result = await screened_value(result, label=f"prompt:{name}", what="prompt")
        return result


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
                yield await screened_value(msg, label=f"resource:{self._uri}", what="notification")
            else:
                logger.debug("ResourceSubscription: ignored an unrelated message")


# ---------------------------------------------------------------------------
# Error type
# ---------------------------------------------------------------------------


async def _screened(
    result: Any, *, label: str, what: str, note: str = "", bridge: str = "", mode: TextMode = TextMode.READ
) -> Any:
    """*result* as the content firewall lets it travel on (#10552, #23706); raises when it is withheld.

    Binary data in its place (``security.mcp_binary_fields``) is not read as text and comes back as it was.
    """
    try:
        data = binary.binary_fields(result, what=what, bridge=bridge, tool=label)
        read = binary.with_values(result, dict.fromkeys(data, "")) if data else result
        reason = _over_limit(read, sum(map(len, data.values())))
        if reason:
            note_withheld(ContentSource.MCP.value, UNCHECKED)
        else:
            safe, reason = await _checked(read, result_text(read), label=label, mode=mode)
            if not reason:
                return result if safe is read else binary.with_values(safe, data)
        detail = "" if reason == "flagged" else f" ({reason})"
    except Exception as exc:  # noqa: BLE001 -- any failure must withhold, and its message may quote the result
        logger.warning("MCPClient: inspection of %s failed: %s", label, type(exc).__name__)
        note_withheld(ContentSource.MCP.value, UNCHECKED)
        detail = " (inspection failed)"
    message = f"MCP {what}: {WITHHELD_STATUS}{detail}"
    withheld = MCPContentWithheld(code=-32603, message=f"{message} {note}" if note else message)
    withheld.may_have_run = bool(note)  # a note is given only for the answer to a tool call
    raise withheld


class MCPCallLost(ConnectionError):
    """A tool call was sent and its reply was lost, so the tool may have run (#23752)."""

    may_have_run = True


class MCPError(Exception):
    """Raised when the MCP server returns a JSON-RPC error object."""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(f"MCP error {code}: {message}")
        self.code = code
        self.data = data


class MCPContentWithheld(MCPError, ContentWithheld):
    """The server answered, and the content firewall withheld the answer (#23706)."""

    may_have_run = False
