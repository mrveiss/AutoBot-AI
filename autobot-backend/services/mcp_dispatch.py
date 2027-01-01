# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Dynamic MCP tool dispatch service for agent runtime (#2513).

Bridges the MCP registry to the tool handler so that agents can call any
registered MCP tool without hardcoded routing in _dispatch_tool_call().

Architecture:
  _dispatch_tool_call() (tool_handler.py)
        |
        v
  MCPDispatcher.dispatch(tool_name, arguments)
        |
        v
  MCP bridge endpoint  (e.g. /api/filesystem/mcp/<tool_name>)

The dispatcher loads tool metadata from the registry on first use and
caches it locally.  Cache can be refreshed explicitly via refresh_tool_cache().

Cache TTL and RBAC filtering added in #2598.
"""

import time
import uuid
from functools import partial
from urllib.parse import urlsplit, urlunsplit

import aiohttp

from autobot_shared.auth.permissions import ROLE_PERMISSIONS, Role, role_value
from autobot_shared.http_client import get_http_client
from autobot_shared.http_egress_guard import EGRESS_POLICY
from autobot_shared.logging_manager import get_logger
from autobot_shared.node_proxy import key_headers_for
from autobot_shared.security.failure_description import describe_failure
from autobot_shared.ssot_config import config
from services.mcp_admin_access import (
    bridge_call_failure,
    bridge_refusal,
    record_admin_tool,
    recorded_call,
    refusal_at_send,
    role_for_dispatch,
)
from services.mcp_approval_grant import grant_headers, grant_refusal
from services.mcp_bridge_body import bridge_body
from services.mcp_external_merge import merge_external_tools
from services.mcp_result_screen import screened_outcome
from services.mcp_tool_routes import (
    ADMIN_GATED_BRIDGES,
    GET_TOOLS,
    IN_PROCESS_ONLY_BRIDGES,
    run_agent_id,
    run_task_id,
)
from services.worker_call_context import read_call_context

logger = get_logger(__name__)

# #13228 stage 2: role -> the permission *values* it holds, built once. The shadow
# runs on every dispatch and rebuilding a 50+ element set per call is needless.
_ROLE_PERMISSION_VALUES: "dict[Role, frozenset[str]]" = {
    role: frozenset(p.value for p in perms) for role, perms in ROLE_PERMISSIONS.items()
}

# #13265: minimum run-JWT scopes per isolated bridge. resolve_mode() forces
# SUBPROCESS for filesystem_mcp, browser_mcp and vnc_mcp regardless of config,
# so these are the bridges whose workers validate a run JWT. Unlisted bridges
# get the safest scope, matching services/run_jwt._FALLBACK_SCOPES.
_BRIDGE_RUN_JWT_SCOPES: dict[str, list[str]] = {
    "filesystem_mcp": ["mcp:filesystem"],
    "browser_mcp": ["mcp:web_fetch"],
    "vnc_mcp": ["task:read"],
}
_DEFAULT_BRIDGE_SCOPES: list[str] = ["task:read"]


class MCPDispatcher:
    """Routes unknown tool calls to registered MCP bridges via the registry.

    Caches tool metadata fetched from the registry so that repeated tool
    calls do not incur extra HTTP round-trips for discovery.

    Cache refreshes automatically after CACHE_TTL_SECONDS (#2598).

    #14523: the original admin gate was a blocklist of seven Redis command
    substrings (#2598), checked before every real tool lookup. It is retired
    here: ``dispatch()`` now denies on the same
    canonical-RBAC verdict ``_would_deny`` already computed for stage 2's
    shadow log, rather than a second, hand-maintained pattern list. Proven
    equivalent for the blocklist's real targets before removal — every live
    tool it matched (``redis_client_list``, ``redis_slowlog``) and every
    pattern with no live tool yet (``config_set``, ``config_rewrite``,
    ``debug``, ``flushdb``, ``flushall``, all declared ahead of time in
    ``mcp_tool_permissions._DECLARED_AHEAD_OF_TIME``) resolve through
    ``mcp_tool_permissions.TOOL_PERMISSIONS`` to ``Permission.MCP_MANAGE``,
    which only the admin role holds — see the #14523 PR body for the set
    comparison.
    """

    CACHE_TTL_SECONDS: int = 60

    def __init__(self) -> None:
        """Initialize dispatcher with empty tool cache."""
        self._tool_cache: dict[str, dict] = {}
        self._cache_loaded = False
        self._cache_timestamp: float = 0.0
        # #13228 stage 2: (tool, role, reason) triples already reported, so the
        # shadow log stays an inventory rather than a per-call stream.
        self._rbac_shadow_seen: "set[tuple[str, str, str]]" = set()

    # ------------------------------------------------------------------
    # Cache management
    # ------------------------------------------------------------------

    async def _ensure_cache_fresh(self) -> None:
        """Refresh the tool cache if it is empty or older than CACHE_TTL_SECONDS (#2598)."""
        age = time.monotonic() - self._cache_timestamp
        if not self._cache_loaded or age > self.CACHE_TTL_SECONDS:
            await self.refresh_tool_cache()

    async def refresh_tool_cache(self) -> int:
        """Fetch all tools from the MCP registry and populate the local cache.

        Makes a single HTTP request to /api/mcp/tools which aggregates all
        bridges.  Returns the number of tools cached.
        """
        backend_url = config.backend_url
        try:
            http_client = get_http_client()
            async with await http_client.get(
                f"{backend_url}/api/mcp/tools",
                headers=await key_headers_for(backend_url),  # #22474: the listing route names this caller
                timeout=aiohttp.ClientTimeout(total=5),
                guard_egress=EGRESS_POLICY,
            ) as response:
                if response.status != 200:
                    logger.warning(
                        "MCPDispatcher: registry returned %s when refreshing tools",
                        response.status,
                    )
                    return 0
                data = await response.json()
                tools = data.get("tools", [])
                self._tool_cache = {tool["name"]: tool for tool in tools}
                await self._merge_external_tools()
                self._cache_loaded = True
                self._cache_timestamp = time.monotonic()
                logger.info(
                    "MCPDispatcher: cached %d tools from registry",
                    len(self._tool_cache),
                )
                return len(self._tool_cache)
        except aiohttp.ClientError as exc:
            logger.warning("MCPDispatcher: HTTP error refreshing tool cache: %s", type(exc).__name__)
            return 0
        except Exception as exc:
            logger.warning("MCPDispatcher: failed to refresh tool cache: %s", type(exc).__name__)
            return 0

    async def _merge_external_tools(self) -> None:
        """Merge admin-configured external MCP server tools into the cache (#11542)."""
        await merge_external_tools(self._tool_cache)

    # ------------------------------------------------------------------
    # Tool lookup
    # ------------------------------------------------------------------

    def find_tool(self, tool_name: str) -> dict | None:
        """Return the cached tool entry for tool_name, or None if not found."""
        return self._tool_cache.get(tool_name)

    async def ensure_loaded(self) -> None:
        """Load the tool cache once if it never has been (#18430: one public way, not ``_cache_loaded``)."""
        if not self._cache_loaded:
            await self.refresh_tool_cache()

    async def has_tool(self, tool_name: str) -> bool:
        """Whether *tool_name* is in the registry, loading the cache first if needed."""
        await self.ensure_loaded()
        return self.find_tool(tool_name) is not None

    # ------------------------------------------------------------------
    # Dispatch
    # ------------------------------------------------------------------

    def _would_deny(self, tool_name: str, role: str) -> str | None:
        """Return why canonical RBAC refuses this call, or None to permit (#13228/#14523).

        Stage 2 (#13228) used this for shadow logging only — the caller never
        acted on it. Stage 3 (#14523) promotes it to the actual decision
        ``dispatch()`` enforces, now that #14494 has proven the precondition
        this needs: every tool the twelve governed bridges register carries an
        exact ``TOOL_PERMISSIONS`` entry, so "undeclared" here means a tool
        that should not have reached production, not a working call about to
        break.

        Two distinct outcomes, kept distinct because they need different fixes:
        an undeclared tool needs a declaration; a declared one the role lacks
        needs a grant (or is the guard working as intended).
        """
        if not self._tool_cache:
            # An empty cache means the registry never answered, not that every
            # tool is undeclared (refresh_tool_cache swallows failures and
            # returns 0). Reporting "undeclared" here would fill the inventory
            # with an infrastructure outage dressed as a policy gap — and
            # enforcing on that same signal would let a registry blip deny
            # every MCP call. No cache, no verdict.
            return None

        entry = self._tool_cache.get(tool_name)
        declared = entry.get("required_permission") if isinstance(entry, dict) else None
        if declared is None:
            return "undeclared"

        # #13854 removed an ``is_admin_role`` short-circuit that stood here. It
        # existed because ``superadmin`` was not a ``Role`` member, so resolving
        # it through ``Role()`` raised and reported the most privileged role in
        # the system as denied on every tool. It is a Role member now, so the
        # canonical mapping answers for it like any other role — and since #19125
        # (owner decision 2026-10-21) that mapping gives superadmin admin's
        # permissions, so an MCP tool requiring one is admitted for it exactly
        # as for admin, through the written-down grant and not through
        # ``ADMIN_ROLES`` membership.
        try:
            # role_value(), not str(): a ``Role`` member stringifies to
            # "Role.ADMIN" and would be reported as unknown-role (#14944).
            held = _ROLE_PERMISSION_VALUES[Role(role_value(role).lower())]
        except (ValueError, KeyError, TypeError):
            # An unrecognised role string is itself worth surfacing rather than
            # silently treating as permitted. TypeError covers a role that is not
            # a str/Role at all (#14944): this gate denies and reports it rather
            # than raising out of a dispatch, which is the same fail-closed
            # answer an unknown role already gets.
            return f"unknown-role:{role}"
        return None if declared in held else f"missing:{declared}"

    def _log_rbac_shadow(self, tool_name: str, role: str, reason: str | None) -> None:
        """Log a canonical-RBAC refusal (#13228 stage 2, now #14523's enforced verdict).

        Deduplicated on ``(tool, role, reason)``. The deliverable is the *set* of
        distinct disagreements, so repeating one per call would multiply the
        volume without adding a fact — an agent loop touching one undeclared
        tool would otherwise emit a warning per iteration.
        """
        if reason is None:
            return
        seen_key = (tool_name, role, reason)
        if seen_key in self._rbac_shadow_seen:
            return
        self._rbac_shadow_seen.add(seen_key)
        logger.warning(
            "MCPDispatcher[rbac-shadow]: role=%s tool=%s denied (%s) — #13228/#14523",
            role,
            tool_name,
            reason,
        )

    @staticmethod
    def _denial_response(tool_name: str, reason: str) -> dict:
        """Build the refusal payload for a canonical-RBAC denial (#14523)."""
        return {
            "success": False,
            "result": f"Tool {tool_name} denied: caller lacks the required permission ({reason})",
            "bridge": None,
        }

    async def dispatch(
        self,
        tool_name: str,
        arguments: dict,
        role: str = "user",
        session_id: str | None = None,
        user_id: str | None = None,
        person_approved: bool = False,
    ) -> dict:
        """Dispatch a tool call to its registered MCP bridge.

        Refreshes the tool cache if stale (TTL-based, #2598).
        Denies on the canonical-RBAC verdict from ``_would_deny`` (#13228/#14523)
        — an undeclared tool, or a declared one the caller's role lacks.

        Issue #3232: emits agent.tool.call before dispatch and
        agent.tool.result after, with sensitive argument redaction.

        Args:
            tool_name: Tool name from the LLM tool call.
            arguments: Tool arguments dict.
            role: Caller role — "admin" or "user" (default).
            user_id: VERIFIED caller identity from the authenticated context (#20709); never
                taken from ``arguments``. None means a system call (audited as such).
            person_approved: A person approved exactly this call (the AI line's grant, set by the chat dispatcher
                only, #23347). The bridge request then carries a server-signed grant; never read from ``arguments``.

        Returns:
            Dict with keys: success (bool), result (str | dict), bridge (str | None).
        """
        from chat_workflow.cot_events import emit_tool_call, emit_tool_result
        from chat_workflow.typed_values import scrub_result

        await self._ensure_cache_fresh()

        tool = self.find_tool(tool_name)
        admin_bridge = tool.get("bridge") if tool and tool.get("bridge") in ADMIN_GATED_BRIDGES else None
        if admin_bridge:  # #22474: the turn's role AND the role the account holds now
            role = await role_for_dispatch(user_id, role, admin_bridge, tool_name)

        # #14523: _would_deny decides.
        verdict = self._would_deny(tool_name, role)
        self._log_rbac_shadow(tool_name, role, verdict)
        if verdict is not None:
            if admin_bridge:
                await record_admin_tool(user_id, tool_name, admin_bridge, "denied", session_id=session_id)
            return self._denial_response(tool_name, verdict)

        if not tool:
            return {
                "success": False,
                "result": f"Unknown tool: {tool_name}",
                "bridge": None,
            }

        bridge = tool.get("bridge", "unknown")
        endpoint = tool.get("endpoint", "")

        _cot_start = emit_tool_call(tool_name, arguments, session_id=session_id)
        call = partial(
            self._call_bridge,
            tool_name,
            bridge,
            endpoint,
            arguments,
            role,
            user_id=user_id,
            session_id=session_id,
            person_approved=person_approved,
        )
        result = await (recorded_call(user_id, tool_name, admin_bridge, session_id, call) if admin_bridge else call())
        result = scrub_result(tool_name, arguments, result)  # #24000: a result may repeat a typed password
        emit_tool_result(
            tool_name,
            result.get("result", ""),
            _cot_start,
            success=result.get("success", False),
            bridge=bridge,
            session_id=session_id,
        )
        return result

    @staticmethod
    def _mint_bridge_jwt(
        bridge: str,
        tool_name: str,
        user_id: str | None = None,
        user_role: str | None = None,
        session_id: str | None = None,
        workspace_company: str | None = None,
    ) -> str | None:
        """Mint a short-lived run JWT scoped to *bridge* (#13265), bound to the verified caller when given (#23347).

        Returns None when no signing secret is configured. That is not silent:
        it is logged, and the worker then rejects the call itself with a
        -32001 whenever MCP_RUN_JWT_ENFORCE is on. Failing to mint must not
        crash dispatch for deployments that run with enforcement off.
        """
        from services.run_jwt import mint_run_jwt

        scopes = _BRIDGE_RUN_JWT_SCOPES.get(bridge, _DEFAULT_BRIDGE_SCOPES)
        try:
            return mint_run_jwt(
                run_id=str(uuid.uuid4()),
                task_id=run_task_id(tool_name),
                agent_id=run_agent_id(bridge),
                tenant_id="default",
                scope=scopes,
                user_id=user_id,
                user_role=user_role,
                chat_session_id=session_id,
                workspace_company=workspace_company,
            )
        except (RuntimeError, ValueError) as exc:
            logger.warning(
                "MCPDispatcher: could not mint run JWT for bridge %s tool %s: %s "
                "— isolated call will be rejected if MCP_RUN_JWT_ENFORCE is set",
                bridge,
                tool_name,
                exc,
            )
            return None

    @staticmethod
    async def _call_external_bridge(
        tool_name: str, arguments: dict, role: str, user_id: str | None = None, session_id: str | None = None
    ) -> dict:
        """Route a tool call to MCPExternalBridge (#11542) and adapt its result shape.

        MCPExternalBridge.call_tool() applies the owning server's own
        allowed_roles check before ever connecting — a refusal there comes
        back as success=False with the reason in result, same as any other
        bridge failure, not a distinct denial shape.
        """
        from services.mcp_external_bridge import get_mcp_external_bridge

        outcome = await get_mcp_external_bridge().call_tool(
            tool_name, arguments, role=role, user_id=user_id, session_id=session_id
        )
        adapted = {
            "success": outcome.success,
            "result": outcome.result if outcome.success else outcome.error,
            "bridge": "external",
        }
        return {**adapted, "may_have_run": True} if outcome.may_have_run is True else adapted

    @staticmethod
    def _resolve_bridge_url(endpoint: str) -> str:
        """Resolve a registry bridge endpoint against the backend origin (#18355).

        Registry entries carry a relative path (``/api/<bridge>/mcp/<tool>``) and the
        shared HTTP client has no base URL, so the in-process fallback must anchor it
        here, in this one place. An absolute endpoint is accepted only when it already
        points at the backend origin; anything else is refused (the registry never
        emits one, and a foreign origin would turn a tool call into an SSRF primitive).
        The result is still posted with ``guard_egress=EGRESS_POLICY``.
        """
        backend = urlsplit(config.backend_url)
        target = urlsplit(endpoint)
        if target.scheme or target.netloc:
            if (target.scheme, target.netloc) != (backend.scheme, backend.netloc):
                raise ValueError("bridge endpoint is not on the backend origin")
            return endpoint
        path = "/" + endpoint.lstrip("/")
        return urlunsplit((backend.scheme, backend.netloc, backend.path.rstrip("/") + path, "", ""))

    @classmethod
    def _bridge_request_kwargs(
        cls,
        tool_name: str,
        bridge: str,
        arguments: dict,
        role: str,
        user_id: str | None,
        session_id: str | None,
        ok: bool,
        workspace: str | None = None,
    ) -> dict:
        """Body (#18122) and headers (#23347) of the in-process bridge request: the caller's short-lived run JWT,
        so the bridge's ``get_current_user`` resolves the chat user, plus the signed single-use grant for a
        person-approved call to a bridge that redeems one."""
        headers = grant_headers(tool_name, bridge, arguments, user_id, session_id) if ok else {}
        if jwt := cls._mint_bridge_jwt(bridge, tool_name, user_id, role, session_id, workspace):
            headers["Authorization"] = f"Bearer {jwt}"
        body = {} if tool_name in GET_TOOLS else {"json": bridge_body(bridge, arguments)}
        return {**body, **({"headers": headers} if headers else {})}

    async def _call_bridge(
        self,
        tool_name: str,
        bridge: str,
        endpoint: str,
        arguments: dict,
        role: str = "user",
        user_id: str | None = None,
        session_id: str | None = None,
        person_approved: bool = False,
    ) -> dict:
        """Execute a tool call against an MCP bridge.

        Routes through an isolated subprocess worker when the bridge policy requires it (#3229), else the
        in-process HTTP path. An admin-configured external MCP server (#11542, bridge == "external")
        routes to MCPExternalBridge instead — it has no bridge endpoint or
        isolated-worker policy of its own, and enforces its own per-server
        allowed_roles check using *role*.

        Args:
            tool_name: Name of the tool being called.
            bridge: Bridge identifier (for logging/result metadata).
            endpoint: Registry path of the tool's bridge endpoint (relative to the backend origin).
            arguments: Arguments to pass to the bridge.
            role: Caller role, forwarded to MCPExternalBridge's allowed_roles check.
            user_id: Verified caller identity, forwarded to MCPExternalBridge's audit row (#20709).
            session_id: Chat session, recorded on that audit row (#20709).
            person_approved: Stamp the request with the server-signed grant for this exact call, user and session
                (#23347). Only the in-process HTTP route of a bridge in ``GRANT_BRIDGES`` carries it.

        Returns: Dict with keys: success, result, bridge.
        """
        if bridge == "external":
            return await self._call_external_bridge(tool_name, arguments, role, user_id, session_id)
        if person_approved and (refusal := grant_refusal(bridge, user_id)):
            return {"success": False, "result": refusal, "bridge": bridge}  # #23347: no verified user, no grant

        # Issue #3229: isolated-worker routing.
        from services.mcp_isolated_runtime import get_isolated_registry

        in_process = bridge in IN_PROCESS_ONLY_BRIDGES  # #22474: its limits for a chat are the route's
        isolated = None if in_process else await get_isolated_registry().get_or_create(bridge)
        claim: dict = {}
        if bridge == "filesystem_mcp":  # #22474: the chat's own workspace, checked here where the accounts are
            from services.agent_terminal.bridge_workspace import workspace_claim_for

            claim = await workspace_claim_for(tool_name, user_id, session_id)
        if isolated is not None:
            # #13265: the worker validates a run JWT when MCP_RUN_JWT_ENFORCE=1.
            # It cannot read one from its environment (_WORKER_ENV_ALLOW scrubs
            # MCP_RUN_JWT by design), so it must be passed per request.
            # The worker's token stays unbound (#23347); what was just checked goes beside it (#22474)
            # #24191: no route dependency or Redis there, so the caller and what it reads are sent from here
            outcome = await isolated.call_tool(
                tool_name,
                arguments,
                run_jwt=self._mint_bridge_jwt(bridge, tool_name),
                workspace_claim=claim,
                caller={"role": role_value(role)},
                call_context=partial(read_call_context, bridge, tool_name, arguments),
                recheck=partial(refusal_at_send, user_id, role, bridge, tool_name),
            )
            return await screened_outcome(outcome, tool_name, self.find_tool(tool_name))  # #23752: before any reader

        try:
            http_client = get_http_client()
            url = self._resolve_bridge_url(endpoint)  # #18355: registry endpoints are relative; resolved here
            sent = self._bridge_request_kwargs(
                tool_name, bridge, arguments, role, user_id, session_id, person_approved, claim.get("workspace_company")
            )
            if in_process and "Authorization" not in sent.get("headers", {}):  # #22474: unmarked, it reads as a person
                return {"success": False, "result": "no run token could be made for this call", "bridge": bridge}
            # sock_connect: a connect that times out is told apart from a reply that does, as nothing ran (#22474)
            limit = aiohttp.ClientTimeout(total=30, sock_connect=config.timeout.connect)
            pending = (
                http_client.get(url, timeout=limit, guard_egress=EGRESS_POLICY, **sent)
                if tool_name in GET_TOOLS
                else http_client.post(url, timeout=limit, guard_egress=EGRESS_POLICY, **sent)
            )
            async with await pending as response:
                if response.status == 200:
                    outcome = {"success": True, "result": await response.json(), "bridge": bridge}
                    return await screened_outcome(outcome, tool_name, self.find_tool(tool_name))
                return bridge_refusal(bridge, tool_name, response.status, await response.text())
        except Exception as exc:
            logger.error("MCPDispatcher: error calling %s via %s: %s", tool_name, bridge, describe_failure(exc))
            return bridge_call_failure(bridge, exc)

    # ------------------------------------------------------------------
    # Tool definition export
    # ------------------------------------------------------------------

    def get_tool_definitions(self, role: str = "user") -> list[dict]:
        """Return tool definitions in LLM-injectable format.

        A tool is excluded when *role* fails its canonical-RBAC check (#2598,
        folded into the canonical path at #14523) — this covers both an
        under-privileged role and an undeclared tool, so the LLM is never
        offered a tool that ``dispatch()`` would refuse anyway.
        Each entry contains name, description (prefixed with bridge name),
        and parameters (from the tool's input_schema).

        Args:
            role: Caller role — "admin" or "user" (default).

        Returns:
            List of tool definition dicts.
        """
        return [
            {
                "name": tool["name"],
                "description": f"[{tool['bridge']}] {tool['description']}",
                "parameters": tool.get("input_schema", {}),
            }
            for tool in self._tool_cache.values()
            if self._would_deny(tool["name"], role) is None
        ]


# ---------------------------------------------------------------------------
# Module-level singleton
# ---------------------------------------------------------------------------

_dispatcher: MCPDispatcher | None = None


def get_mcp_dispatcher() -> MCPDispatcher:
    """Return the singleton MCPDispatcher instance (created on first call)."""
    global _dispatcher
    if _dispatcher is None:
        _dispatcher = MCPDispatcher()
    return _dispatcher
