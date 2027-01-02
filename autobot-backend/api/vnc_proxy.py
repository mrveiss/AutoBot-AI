# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
VNC WebSocket Proxy - Route VNC traffic through backend for agent observation

Provides WebSocket proxying for both VNC connections:
- /api/vnc-proxy/desktop → the desktop VM: the SLM's registered VNC desktop node (no main-machine fallback)
- /api/vnc-proxy/browser → Browser VM VNC (uses NetworkConstants.BROWSER_VM_IP)

This allows the backend (where agent runs) to observe and log VNC traffic,
enabling the agent to see what users are viewing in real-time.
"""

import asyncio
import os
import ssl
import uuid
from functools import lru_cache

import aiohttp
from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket
from fastapi.responses import Response

from api.desktop_control_lock import (
    acquire_human_control,
    get_control_lock_state,
    release_human_control,
)
from api.schemas_desktop_host import DesktopVmEndpointResponse
from api.schemas_system import (
    DesktopControlAcquireRequest,
    DesktopControlLockResponse,
    DesktopControlReleaseRequest,
    VncProxyStatusResponse,
)
from api.user_ssh_hosts import HostViewer, host_viewer
from api.vnc_handshake_bridge import get_vnc_password
from api.vnc_host_target import DesktopVm, desktop_vm_password, find_desktop_vm, resolve_desktop_vm, resolve_host_id
from api.ws_security import enforce_ws_desktop_auth, enforce_ws_origin, require_ws_desktop
from auth_middleware import get_current_user
from autobot_shared.env_utils import env_int
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.http_client import get_http_client
from autobot_shared.http_egress_guard import EGRESS_POLICY, assert_egress_policy
from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure
from autobot_shared.ssot_config import config
from autobot_shared.tls import fleet_ca_path, get_internal_tls_context
from autobot_shared.vnc_relay import VNC_UPSTREAM_SCHEME, AiohttpUpstream, relay_authenticated, websockify_url
from autobot_shared.vnc_rfb_auth import VncAuthError
from autobot_shared.websocket_subprotocol import accept_websocket
from constants.network_constants import NetworkConstants
from services.vnc_observations import BROWSER_VNC, DESKTOP_VNC
from type_defs.common import Metadata

router = APIRouter(dependencies=[Depends(require_ws_desktop)])  # every WebSocket route, also a later one (#14963)
logger = get_logger(__name__)

VNC_OBSERVATION_TIMEOUT_S = env_int("AUTOBOT_VNC_OBSERVATION_TIMEOUT_S", 1)
VNC_STATUS_PROBE_TIMEOUT_S = env_int("AUTOBOT_VNC_STATUS_PROBE_TIMEOUT_S", 5)
# noVNC page path (#22144): one SSOT value for the upstream fetch and probe. The proxy's own route stays the literal
# `/{vnc_type}/vnc.html`: it is AutoBot's public URL that the frontends call, and the static route guards read it.
VNC_CLIENT_PATH = config.port.vnc_client_path

REGISTRY_VNC_TYPES = frozenset({DESKTOP_VNC})  # the desktop VM is the SLM's registered node (find_desktop_vm)


def _known_type(vnc_type: str) -> bool:
    return vnc_type in VNC_ENDPOINTS or vnc_type in REGISTRY_VNC_TYPES


def _require_known_type(vnc_type: str) -> None:
    if not _known_type(vnc_type):
        raise HTTPException(status_code=404, detail=f"Unknown VNC type: {vnc_type}")


async def _upstream_endpoint(vnc_type: str, vm: DesktopVm | None = None) -> str:
    """The upstream noVNC base URL: the registered desktop node for "desktop" (*vm* when already resolved)."""
    if vnc_type in REGISTRY_VNC_TYPES:
        vm = vm or await resolve_desktop_vm()
        return f"{VNC_UPSTREAM_SCHEME}://{vm.host}:{vm.web_port}"
    return VNC_ENDPOINTS[vnc_type]


@lru_cache(maxsize=1)
def _trust_in(ca_path: str, written_ns: int) -> ssl.SSLContext:
    """The context that trusts the CA file as written at *written_ns*; a new one per asset ends connection reuse."""
    return get_internal_tls_context(ca_path=ca_path)


@lru_cache(maxsize=1)
def _trust_without_a_file() -> ssl.SSLContext:
    """The context for a node when no CA file is there. The node's address is not passed on: the shared context
    turns verification off for a loopback address when no CA is there."""
    return get_internal_tls_context()


def _node_tls_from_files() -> ssl.SSLContext:
    """How a node's certificate is checked: nodes have theirs from the fleet's own CA, in no system trust store.

    An update can place or replace that CA while this process runs, so the files are looked at on every call and
    a file's context is kept only for the file as it was read (#22144). The context without a file is built once.
    """
    for ca_path in filter(None, (config.misc.tls_ca_path, fleet_ca_path())):
        try:
            return _trust_in(ca_path, os.stat(ca_path).st_mtime_ns)
        except OSError:  # no such file, or not one this process may look at
            continue
    return _trust_without_a_file()


async def _node_tls() -> ssl.SSLContext:
    """The context for a connection to the node; the files are read off the event loop."""
    return await asyncio.to_thread(_node_tls_from_files)


async def _proxy_password(vnc_type: str, vm: DesktopVm | None = None) -> bytes:
    """The password the proxy answers the VNC server with: the connected node's for the desktop VM."""
    if vnc_type in REGISTRY_VNC_TYPES:
        return await desktop_vm_password(vm or await resolve_desktop_vm())
    return await get_vnc_password(vnc_type)


def _close_reason(exc: HTTPException) -> str:
    """The stable code (or the plain detail) of a refusal, as a websocket close reason."""
    detail = exc.detail
    return str(detail.get("code") if isinstance(detail, dict) else detail)[:120]


async def _authenticate_then_relay(websocket: WebSocket, vnc_ws, vnc_type: str, vm: DesktopVm | None = None) -> None:
    """Hand the connected upstream to the shared RFB relay (#16299), injecting this backend's password lookup.

    Raises VncAuthError (caught by the caller) on any handshake failure -- never falls back to an
    unauthenticated or partially-authenticated connection.
    """
    await relay_authenticated(websocket, AiohttpUpstream(vnc_ws), vnc_type, lambda: _proxy_password(vnc_type, vm))


# VNC endpoints
VNC_ENDPOINTS = {
    BROWSER_VNC: f"{VNC_UPSTREAM_SCHEME}://{NetworkConstants.BROWSER_VM_IP}:{NetworkConstants.VNC_PORT}",
}


async def record_observation(vnc_type: str, observation_type: str, data: Metadata):
    """Record a VNC observation for the agent's MCP tools; a failure never affects the desktop connection."""
    try:
        observation = {
            "type": observation_type,
            "data": data,
        }

        # Post to VNC MCP bridge (non-blocking) using singleton HTTP client
        backend_url = config.backend_url
        http_client = get_http_client()
        async with await http_client.post(
            f"{backend_url}/api/vnc/observations/{vnc_type}",
            json=observation,
            timeout=aiohttp.ClientTimeout(total=VNC_OBSERVATION_TIMEOUT_S),
            guard_egress=EGRESS_POLICY,
        ):
            pass  # Just fire and forget, we don't need the response
    except Exception as e:
        # Don't fail the proxy if observation recording fails
        logger.warning("Failed to record observation for %s: %s", vnc_type, describe_failure(e))


async def _audit_control_lock_change(action: str, session_id: str, current_user: dict) -> None:
    """Best-effort audit log for a control-lock acquire/release (#12002).

    Uses integrations.desktop_tracking (Issue #873), the existing desktop
    activity audit hook. Never raises -- a transient PostgreSQL/session-factory
    error must not block the safety-critical lock operation, and neither must a
    missing/unauthenticated user_id.
    """
    raw_user_id = current_user.get("user_id")
    if not raw_user_id:
        logger.debug("Skipping control-lock audit for %s: no user_id on caller", action)
        return
    try:
        user_id = uuid.UUID(raw_user_id)
    except (ValueError, TypeError):
        logger.debug("Skipping control-lock audit for %s: non-UUID user_id", action)
        return

    try:
        from integrations.desktop_tracking import track_desktop_action
        from user_management.database import get_async_session_factory

        session_factory = get_async_session_factory()
        async with session_factory() as db:
            await track_desktop_action(
                db=db,
                user_id=user_id,
                action=action,
                session_id=session_id,
                app_name=current_user.get("username"),
            )
            await db.commit()
    except RuntimeError as e:
        # Defensive: session factory unavailable (e.g. startup race) -- non-fatal.
        logger.debug("Control-lock audit skipped (PostgreSQL unavailable): %s", e)
    except Exception as e:
        logger.warning("Control-lock audit logging failed for %s (non-fatal): %s", action, e)


@router.post("/{vnc_type}/control/acquire", response_model=DesktopControlLockResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="acquire_desktop_control",
    error_code_prefix="VNC_PROXY_CONTROL",
)
async def acquire_desktop_control(
    vnc_type: str,
    request: DesktopControlAcquireRequest,
    current_user: dict = Depends(get_current_user),
    viewer: HostViewer = Depends(host_viewer),
):
    """
    Human takeover: acquire the desktop control-lock (#12002, #11506 T1).

    Muting the agent's actuation calls (api.vnc_manager / api.vnc_mcp) until
    this is released or its idle-TTL expires.
    """
    _require_known_type(vnc_type)
    resolve_host_id(viewer, request.session_id)  # the lock key is the selected /secrets host (#22145)

    owner = current_user.get("username") or "unknown"
    result = await acquire_human_control(request.session_id, owner)
    await _audit_control_lock_change("control_lock_acquire", request.session_id, current_user)

    return {
        "success": result["success"],
        "session_id": request.session_id,
        "owner": result["owner"],
        "human_active": result["human_active"],
        "message": result["message"],
    }


@router.post("/{vnc_type}/control/release", response_model=DesktopControlLockResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="release_desktop_control",
    error_code_prefix="VNC_PROXY_CONTROL",
)
async def release_desktop_control(
    vnc_type: str,
    request: DesktopControlReleaseRequest,
    current_user: dict = Depends(get_current_user),
    viewer: HostViewer = Depends(host_viewer),
):
    """
    Human handback: release the desktop control-lock (#12002, #11506 T1).

    The agent resumes actuation immediately once released.
    """
    _require_known_type(vnc_type)
    resolve_host_id(viewer, request.session_id)  # the lock key is the selected /secrets host (#22145)

    owner = current_user.get("username") or "unknown"
    result = await release_human_control(request.session_id, owner)
    await _audit_control_lock_change("control_lock_release", request.session_id, current_user)

    return {
        "success": result["success"],
        "session_id": request.session_id,
        "owner": result["owner"],
        "human_active": result["human_active"],
        "message": result["message"],
    }


@router.get("/{vnc_type}/control/status", response_model=DesktopControlLockResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_desktop_control_status",
    error_code_prefix="VNC_PROXY_CONTROL",
)
async def get_desktop_control_status(
    vnc_type: str,
    session_id: str = Query(..., min_length=1, description="Selected /secrets infrastructure host id"),
    current_user: dict = Depends(get_current_user),
    viewer: HostViewer = Depends(host_viewer),
):
    """Get current desktop control-lock owner/state (#12002, #11506 T1)."""
    _require_known_type(vnc_type)
    resolve_host_id(viewer, session_id)  # the lock key is the selected /secrets host (#22145)

    lock_state = await get_control_lock_state(session_id)

    return {
        "success": True,
        "session_id": session_id,
        "owner": lock_state["owner"],
        "human_active": lock_state["human_active"],
        "message": (f"Control held by {lock_state['owner']}" if lock_state["owner"] else "Agent has control"),
    }


@router.get("/desktop/endpoint", response_model=DesktopVmEndpointResponse | None)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_desktop_vm_endpoint",
    error_code_prefix="VNC_PROXY",
)
async def get_desktop_vm_endpoint(current_user: dict = Depends(get_current_user)):
    """Where the desktop VM is, from the SLM registry; null when no VNC desktop node is registered."""
    vm = await find_desktop_vm()
    return None if vm is None else {"host": vm.host, "port": vm.web_port}


@router.get("/{vnc_type}/vnc.html", response_model=None)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_vnc_client",
    error_code_prefix="VNC_PROXY",
)
async def get_vnc_client(vnc_type: str, current_user: dict = Depends(get_current_user)):
    """
    Serve noVNC client HTML for specified VNC type

    Issue #744: Requires authenticated user.

    Args:
        vnc_type: 'desktop' or 'browser'
    """
    _require_known_type(vnc_type)

    endpoint = await _upstream_endpoint(vnc_type)

    try:
        http_client = get_http_client()
        async with await http_client.get(
            f"{endpoint}{VNC_CLIENT_PATH}", ssl=await _node_tls(), guard_egress=EGRESS_POLICY
        ) as response:
            if response.status == 200:
                content = await response.read()
                return Response(
                    content=content,
                    media_type="text/html; charset=utf-8",
                    headers={
                        "Cache-Control": "no-cache, no-store, must-revalidate",
                        "Pragma": "no-cache",
                        "Expires": "0",
                    },
                )
            else:
                raise HTTPException(
                    status_code=response.status,
                    detail=f"VNC server returned {response.status}",
                )
    except aiohttp.ClientError as e:
        logger.error("Failed to fetch noVNC page %s from %s: %s", VNC_CLIENT_PATH, endpoint, e)
        raise HTTPException(status_code=503, detail="VNC server unavailable")


@router.get("/{vnc_type}/status", response_model=VncProxyStatusResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_vnc_status",
    error_code_prefix="VNC_PROXY",
)
async def get_vnc_status(vnc_type: str, current_user: dict = Depends(get_current_user)):
    """
    Check if VNC server is accessible

    Issue #744: Requires authenticated user.

    Args:
        vnc_type: 'desktop' or 'browser'
    """
    return await probe_vnc_status(vnc_type)


async def probe_vnc_status(vnc_type: str) -> Metadata:
    """Whether the VNC server of *vnc_type* serves its noVNC page."""
    _require_known_type(vnc_type)

    endpoint = await _upstream_endpoint(vnc_type)

    try:
        http_client = get_http_client()
        async with await http_client.get(
            f"{endpoint}{VNC_CLIENT_PATH}",
            timeout=aiohttp.ClientTimeout(total=VNC_STATUS_PROBE_TIMEOUT_S),
            ssl=await _node_tls(),
            guard_egress=EGRESS_POLICY,
        ) as response:
            accessible = response.status == 200
            return {
                "vnc_type": vnc_type,
                "endpoint": endpoint,
                "accessible": accessible,
                "status": response.status,
            }
    except Exception as e:
        logger.error("Failed to check VNC status for %s: %s", vnc_type, e)
        return {
            "vnc_type": vnc_type,
            "endpoint": endpoint,
            "accessible": False,
            "error": "Internal server error",
        }


@router.get("/{vnc_type}/{path:path}", response_model=None)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="proxy_vnc_assets",
    error_code_prefix="VNC_PROXY",
)
async def proxy_vnc_assets(vnc_type: str, path: str, current_user: dict = Depends(get_current_user)):
    """
    Proxy noVNC static assets (JS, CSS, images, etc.)

    Issue #744: Requires authenticated user.

    Args:
        vnc_type: 'desktop' or 'browser'
        path: Asset path (e.g., 'core/rfb.js', 'app/ui.js')
    """
    _require_known_type(vnc_type)

    endpoint = await _upstream_endpoint(vnc_type)

    try:
        http_client = get_http_client()
        async with await http_client.get(
            f"{endpoint}/{path}", ssl=await _node_tls(), guard_egress=EGRESS_POLICY
        ) as response:
            if response.status == 200:
                content = await response.read()

                # Determine content type
                content_type = response.headers.get("Content-Type", "application/octet-stream")

                return Response(
                    content=content,
                    media_type=content_type,
                    headers={
                        "Cache-Control": "public, max-age=3600",
                    },
                )
            else:
                raise HTTPException(
                    status_code=response.status,
                    detail=f"Asset not found: {path}",
                )
    except aiohttp.ClientError as e:
        logger.error("Failed to fetch asset %s from %s: %s", path, endpoint, e)
        raise HTTPException(status_code=503, detail="VNC server unavailable")


@router.websocket("/{vnc_type}/websockify")
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="websocket_proxy",
    error_code_prefix="VNC_PROXY",
)
async def websocket_proxy(websocket: WebSocket, vnc_type: str):
    """
    WebSocket proxy for VNC connections

    Proxies WebSocket traffic between frontend and VNC server,
    allowing backend to observe and log VNC traffic for agent

    Issue #12002 (#11506 T1): this is the human's input path -- raw RFB
    protocol frames forwarded straight through to the VNC server by
    forward_client_to_upstream. It never calls into api.vnc_manager's xdotool
    endpoints, so human input is inherently NEVER gated by the desktop
    control-lock; only the agent's actuation calls are (see
    api.desktop_control_lock / the /control/acquire /control/release
    endpoints above, which a human explicitly calls to take/release control).

    Args:
        vnc_type: 'desktop' or 'browser'
    """
    if not await enforce_ws_origin(websocket):
        return

    # Issue #14959: this is full keyboard/mouse/framebuffer access to the
    # canonical desktop -- authenticate before accept() so a rejection is a
    # handshake failure, never a mid-stream close after RFB frames flowed.
    #
    # #14964: a paired-device credential must additionally hold BOTH desktop
    # capabilities -- this socket grants input as inseparably as it grants
    # view. See enforce_ws_desktop_auth for why they cannot be split here.
    user = await enforce_ws_desktop_auth(websocket)
    if user is None:
        return

    # Origin and auth stay pre-accept (a refusal there IS a handshake rejection). Everything after accept
    # closes with a code the client can read: a close before accept is only a 403 on ASGI.
    await accept_websocket(websocket)
    if not _known_type(vnc_type):
        await websocket.close(code=1003, reason=f"Unknown VNC type: {vnc_type}")
        return

    try:
        vm = await resolve_desktop_vm() if vnc_type in REGISTRY_VNC_TYPES else None  # once per connection
        endpoint = await _upstream_endpoint(vnc_type, vm)
    except HTTPException as exc:  # no desktop VM registered, or the registry is unreadable
        await websocket.close(code=1011, reason=_close_reason(exc))
        return
    ws_url = websockify_url(endpoint)
    logger.info(
        "VNC WebSocket proxy connected: %s → %s (user=%s)",
        vnc_type,
        ws_url,
        user.get("username"),
    )

    # Record connection event for MCP; the caller is named in the log line above, never in the record
    await record_observation(vnc_type, "connection", {"status": "connected"})

    try:
        # Pre-check only: aiohttp's ws_connect cannot refuse a redirect, so this site stays baselined (#17576).
        await assert_egress_policy(ws_url)
        http_client = get_http_client()
        # Issue #12119: tracked_session() keeps this VNC WebSocket counted as an
        # in-flight request for its full (potentially hours-long) lifetime, so a
        # concurrent pool resize defers recreation instead of closing it mid-stream.
        async with http_client.tracked_session() as session:
            async with session.ws_connect(ws_url, ssl=await _node_tls()) as vnc_ws:
                await _authenticate_then_relay(websocket, vnc_ws, vnc_type, vm)

    except aiohttp.ClientError as e:
        logger.error("[%s] Failed to connect to VNC WebSocket: %s", vnc_type, e)
        await websocket.close(code=1011, reason="VNC server unavailable")
    except HTTPException as e:  # the desktop VM's password could not be resolved after accept
        logger.error("[%s] VNC credentials refused: %s", vnc_type, _close_reason(e))
        await websocket.close(code=1011, reason=_close_reason(e))
    except VncAuthError as e:
        logger.error("[%s] VNC authentication failed: %s", vnc_type, e)
        await websocket.close(code=1011, reason="VNC authentication failed")
    except Exception as e:
        logger.error("[%s] WebSocket proxy error: %s", vnc_type, e)
        await websocket.close(code=1011, reason="Internal server error")
    finally:
        logger.info("VNC WebSocket proxy closed: %s", vnc_type)
        # Record disconnection event for MCP
        await record_observation(vnc_type, "disconnection", {"status": "closed"})
